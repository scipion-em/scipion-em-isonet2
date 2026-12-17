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
import logging
from enum import Enum
from os.path import basename, exists, splitext
from typing import List

from isonet2 import Plugin
from isonet2.constants import ARCH_CHOICES, CTF_NONE
from isonet2.objects import Isonet2ModelN2N, Isonet2ModelIsonet2N2N

from isonet2.protocols.protocol_base import ProtIsonet2Base
from pyworkflow import BETA

from pyworkflow.protocol import PointerParam, GPU_LIST, StringParam, BooleanParam, FloatParam, GT, IntParam, EnumParam
from pyworkflow.utils import Message, cyanStr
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
                      condition='not isCTFflipped',
                      allowsNull=True,
                      label='CTFs',
                      help='Used to get the defocus of each tomogram. Required if the model was trained with a CTF '
                           'mode other than "None" and the tomograms are not phase-flipped.')
        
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
        withCtf = self._useCtf()
        if withCtf:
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
        if withCtf:
            self.ctfDict = {ctf.getTsId(): ctf.clone(ignoreAttrs=[]) for ctf in inCtfSet if ctf.getTsId() in matchingTsIds}
            self.defocusDict = {ctf.getTsId(): self._getDefocusClosestToZeroTilt(ctf)
                        for ctf in inCtfSet if ctf.getTsId() in matchingTsIds}

    def predictStep(self):
        logger.info(cyanStr(f' Predict step...'))

        args = self._generateArguments()
        Plugin.runIsonet2(self, args, useGpu=True)

    def generatePredictStarFile(self) -> str:
        
        withCtf = self._useCtf()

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

        self._checkUniqueNames({tsId: tomo.getHalfMaps(asList=True)[0] for tsId, tomo in self.tomosDict.items()})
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
        if self._useCtf():
            self._defineSourceRelation(self.inCTFs,outTomoSet)



    # -------------------------- UTILS functions ------------------------------
    def _useCtf(self) -> bool:
        """The defocus is only needed to correct the CTF sign of tomograms that are not phase-flipped."""
        return not self.isCTFflipped.get() and self.inCTFs.get() is not None

    def _getOutputPrefix(self) -> str:
        return 'denoised' if isinstance(self.model.get(), Isonet2ModelN2N) else 'corrected'

    def _getPredictedFile(self, tomo: Tomogram) -> str:
        """IsoNet2 names the results {prefix}_{method}_{arch}_{basename of the first half map}.mrc. The architecture
        is stored inside the model file, so all of them are checked. The whole name is compared because a tsId
        may be contained in another one, e.g. Position_11 and Position_11_3."""
        method = 'n2n' if isinstance(self.model.get(), Isonet2ModelN2N) else 'isonet2-n2n'
        halfName = splitext(basename(tomo.getHalfMaps(asList=True)[0]))[0]
        for arch in ARCH_CHOICES:
            tomoFile = self._getExtraPath(f'{self._getOutputPrefix()}_{method}_{arch}_{halfName}.mrc')
            if exists(tomoFile):
                return tomoFile
        raise Exception(f'tsId = {tomo.getTsId()}: the predicted tomogram was not found. '
                        f'Check the output log for more details.')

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

        cmd.append(f'--output_prefix {self._getOutputPrefix()}')

        return ' '.join(cmd)

    def _createOutputSet(self) -> SetOfTomograms:
        outputSet = SetOfTomograms.create(self._getPath(), template='tomograms%s.sqlite')
        outputSet.copyInfo(self.inTomos.get())

        for tsId, inTomo in self.tomosDict.items():
            tomo = Tomogram()
            tomo.copyInfo(inTomo)
            tomo.setTsId(tsId)
            tomo.setFileName(self._getPredictedFile(inTomo))
            tomo.setMRCSamplingRate()
            outputSet.append(tomo)

        return outputSet

    # --------------------------- INFO functions ------------------------------
    def _validate(self) -> List[str]:
        valmsg = []
        # The CTF mode is a parameter of the protocol that generated the model
        ctfMode = getattr(self.model.getObjValue(), 'ctf_mode', None)
        if ctfMode is not None and ctfMode.get() != CTF_NONE \
                and not self.isCTFflipped.get() and self.inCTFs.get() is None:
            valmsg.append('The model was trained with CTF correction and the tomograms are not phase-flipped: '
                          'the CTFs are required.')
        return valmsg
