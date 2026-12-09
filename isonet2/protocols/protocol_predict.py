# -*- coding: utf-8 -*-
# **************************************************************************
# *
# * Authors:     Scipion Team
# *
# * National Center of Biotechnology, CSIC, Spain
# *
# * This program is free software; you can redistribute it and/or modify
# * it under the terms of the GNU General Public License as published by
# * the Free Software Foundation; either version 2 of the License, or
# * (at your option) any later version.
# *
# * This program is distributed in the hope that it will be useful,
# * but WITHOUT ANY WARRANTY; without even the implied warranty of
# * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# * GNU General Public License for more details.
# *
# * You should have received a copy of the GNU General Public License
# * along with this program; if not, write to the Free Software
# * Foundation, Inc., 59 Temple Place, Suite 330, Boston, MA
# * 02111-1307  USA
# *
# *  All comments concerning this program package may be sent to the
# *  e-mail address 'scipion@cnb.csic.es'
# *
# **************************************************************************
import glob
import logging
import traceback
from enum import Enum
from os.path import exists

from isonet2 import Plugin
from isonet2.objects import Isonet2ModelN2N, Isonet2ModelIsonet2N2N

from isonet2.protocols.protocol_base import ProtIsonet2Base
from pyworkflow import BETA

from pyworkflow.protocol import PointerParam, GPU_LIST, StringParam, BooleanParam, FloatParam, GT, IntParam, EnumParam
from pyworkflow.utils import Message, cyanStr, redStr
from tomo.objects import SetOfTomograms, Tomogram

logger = logging.getLogger(__name__)


class Outputobjects(Enum):
    tomograms = SetOfTomograms


class ProtIsonet2Predict(ProtIsonet2Base):
    """Apply a trained IsoNet model to tomograms to produce denoised or missing-wedge–corrected volumes.
    Prediction utilizes the model's saved cube size and CTF handling options, but allows for runtime adjustments."""

    _label = 'Predict'
    _devStatus = BETA
    _possibleOutputs = Outputobjects

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

        self.failedTsIds = []

    # --------------------------- DEFINE param functions ----------------------
    def _defineParams(self, form):
        form.addSection(label=Message.LABEL_INPUT)
        form.addParam('inTomos', PointerParam,
                        pointerClass='SetOfTomograms',
                        label='Tomograms', important=True,
                        help='Input tomograms with odd-even to predict.')
        form.addParam('model', PointerParam,
                      pointerClass='Isonet2ModelN2N, Isonet2ModelIsonet2N2N',
                      important=True,
                      label='Isonet2 Model',
                      allowsNull=False,
                      help='Select a trained Isonet2 model.'
                      )
        form.addParam('missingWedge_mask', BooleanParam,
                      label='Missing wedge mask',
                      default=True,
                      help='Build and apply a missing-wedge mask to cubic inputs before prediction.'
                      )
        form.addParam('isCTFflipped', BooleanParam,
                      label='Is the input already phase-flipped?',
                      default=False,
                      help='Whether input tomograms are phase flipped.'
                           'Set to "Yes" if the input tomograms have been already CTF phase-flipped.'
                           'This must match the "Is the input already phase-flipped?" value used in Training/Refine protocol.'
                           'Set to "No", the CTF sign is computed from each tomogram\'s defocus.'
                      )
        form.addParam('inCTFs', PointerParam,
                      pointerClass='SetOfCTFTomoSeries',
                      condition='isCTFflipped',
                      label='CTFs',
                      help='Input CTFs to train isonet2.')
        
        form.addParam('padding_factor', FloatParam,
                      label='Padding factor',
                      default=1.5,
                      validators=[GT(0)],
                      help='Cubic padding factor used during tiling to reduce edge effects; '
                           'larger padding reduces seams but increases computation.'
                      )

        form.addHidden(GPU_LIST, StringParam,
                       default='0',
                       label="Choose GPU IDs",
                       help=""
                       )

    # --------------------------- INSERT steps functions ----------------------
    def _insertAllSteps(self):

        self._initialize()
        self._insertFunctionStep(self.predictStep, needsGPU=True)
        self._insertFunctionStep(self.createOutputStep, needsGPU=False)

    # -------------------------- STEPS functions ------------------------------
    def _initialize(self):
        inTomoSet = self.inTomos.get()
        tsIds = set(inTomoSet.getTSIds())
        ctfTsIds = tsIds.copy()
        if self.isCTFflipped:
            inCtfSet = self.inCTFs.get()
            ctfTsIds = set(inCtfSet.getTSIds())
        
        # Check the common elements
        matchingTsIds = tsIds & ctfTsIds
        nonMatchingTsIds = tsIds ^ ctfTsIds
        if not matchingTsIds:
            raise Exception('No matching tsIds were found among the given sets of tomograms and CTFs.')
        if nonMatchingTsIds:
            msg = f'Some non-matching tsIds were found: {nonMatchingTsIds}'
            self.nonMatchingTsIdsMsg.set(msg)
            logger.info(cyanStr(msg))
            self._store(self.nonMatchingTsIdsMsg)
        self.tomosDict = {tomo.getTsId(): tomo.clone() for tomo in inTomoSet if tomo.getTsId() in matchingTsIds}
        if self.isCTFflipped:
            self.ctfDict = {ctf.getTsId(): ctf.clone(ignoreAttrs=[]) for ctf in inCtfSet if ctf.getTsId() in matchingTsIds}
            self.defocusDict = {ctf.getTsId(): self._getDefocusClosestToZeroTilt(ctf)
                        for ctf in inCtfSet if ctf.getTsId() in matchingTsIds}

    def predictStep(self):
        logger.info(cyanStr(f' Predict step...'))

        try:
            args = self._generateArguments()
            Plugin.runIsonet2(self, args, useGpu=True)
        except Exception as e:
            logger.error(redStr(f'Predict step failed with the exception -> {e}'))
            logger.error(traceback.format_exc())

    def generatePredictStarFile(self) -> str:
        
        withCtf = self.isCTFflipped.get()

        labels = ['rlnIndex',
                  'rlnTomoReconstructedTomogramHalf1',
                  'rlnTomoReconstructedTomogramHalf2',
                  'rlnPixelSize',
                  'rlnTiltMin',
                  'rlnTiltMax']
        if withCtf:
            labels += ['rlnDefocus',
                       'rlnVoltage',
                       'rlnSphericalAberration',
                       'rlnAmplitudeContrast']

        rows = []
        for idx, (tsId, tomo) in enumerate(self.tomosDict.items(), start=1):
            acq = tomo.getAcquisition()
            halfMaps = tomo.getHalfMaps(asList=True)
            if not halfMaps or len(halfMaps) != 2:
                raise Exception(f'Tomogram {tsId} does not have exactly two half maps (odd/even).')
            half1, half2 = halfMaps

            row = [idx, half1, half2,
                   tomo.getSamplingRate(),
                   acq.getAngleMin(),
                   acq.getAngleMax()]
            if withCtf:
                row += [self.defocusDict[tsId],
                        acq.getVoltage(),
                        acq.getSphericalAberration(),
                        acq.getAmplitudeContrast()]
            rows.append(row)

        starFile = self._newStarPath()
        with open(starFile, 'w') as f:
            f.write('\n# version 30001\n\ndata_\n\nloop_\n')
            for i, label in enumerate(labels, start=1):
                f.write(f'_{label} #{i}\n')
            for row in rows:
                f.write('\t'.join(str(v) for v in row) + '\n')
            f.write('\n')
        return starFile


    def createOutputStep(self):
        logger.info(cyanStr(f' Registering the output...'))

        outTomoSet = self._createOutputSet()
        outTomoSet.write()

        self._store()

        self._defineOutputs(**{self._possibleOutputs.tomograms.name: outTomoSet})
        self._defineSourceRelation(self.inTomos, outTomoSet)
        self._defineSourceRelation(self.model,outTomoSet)
        if self.isCTFflipped:
            self._defineSourceRelation(self.inCTFs,outTomoSet)



    # -------------------------- UTILS functions ------------------------------
    def _getModelPath(self, model: Isonet2ModelN2N) -> str:
        return model.getPath()

    def _generateArguments(self) -> str:

        self.generatePredictStarFile()
        starFile = self._newStarPath()
        model = self.model.get()
        modelPath = self._getModelPath(model)
        output_dir = self._getExtraPath()
        gpu = ','.join([str(el) for el in self.getGpuList()])

        cmd = [
            'predict',
            f'--star_file {starFile}',
            f'--model {modelPath}',
            f'--output_dir {output_dir}',
            f'--gpuID [{gpu}]',
            f'--padding_factor {self.padding_factor.get()}'
        ]

        if self.missingWedge_mask.get():
            cmd.append('--apply_mw_x1')

        if self.isCTFflipped.get():
            cmd.append('--isCTFflipped')

        if isinstance(self.model.get(), Isonet2ModelN2N):
            cmd.append(f'--output_prefix denoised')
        else:
            cmd.append(f'--output_prefix corrected')

        return ' '.join(cmd)

    def getTomoSet(self):
        return self._getInputTomoSet('inProt')

    def _createOutputSet(self) -> SetOfTomograms:
        tomoFiles = sorted(glob.glob(self._getExtraPath('*.mrc')))
        if not tomoFiles:
            raise Exception('No tomograms were generated by the predict. Check the output log for more details.')

        outputSet = SetOfTomograms.create(self._getPath(), template='tomograms%s.sqlite')
        outputSet.copyInfo(self.inTomos.get())

        for tsId in self.tomosDict:
            for tomoFile in tomoFiles:
                if f'_{tsId}_' in tomoFile:
                    tomo = Tomogram()
                    inTomo = self.tomosDict[tsId]
                    tomo.copyInfo(inTomo)
                    tomo.setTsId(tsId)
                    tomo.setFileName(tomoFile)
                    tomo.setMRCSamplingRate()
                    outputSet.append(tomo)
                    break
        if outputSet.getSize() == 0:
            raise Exception('None of the predicted tomograms could be matched to the input tomograms.')

        return outputSet
