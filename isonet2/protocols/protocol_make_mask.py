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

from isonet2 import Plugin
from isonet2.constants import PREPARE_DATA_PROT, PREDICT_PROT
from isonet2.protocols.protocol_base import ProtIsonet2Base
from pyworkflow import BETA
from pyworkflow.protocol import PointerParam, IntParam, GT, FloatParam, StringParam
from pyworkflow.utils import Message, redStr, cyanStr
from tomo.objects import SetOfTomoMasks, TomoMask

logger = logging.getLogger(__name__)


class Outputobjects(Enum):
    masks = SetOfTomoMasks


class ProtIsonet2MakeMask(ProtIsonet2Base):
    """Generate masks to prioritize regions of interest.
    Masks improve sampling efficiency and training stability."""

    _label = 'Make mask'
    _devStatus = BETA

    _possibleOutputs = Outputobjects


    def __init__(self, **kwargs):
        super().__init__(**kwargs)


    # --------------------------- DEFINE param functions -----------------
    def _defineParams(self, form):
        form.addSection(label=Message.LABEL_INPUT)

        form.addParam('inTomos', PointerParam,
                        pointerClass='SetOfTomograms',
                        label='Tomograms', important=True,
                        help='Input tomograms to generate masks.')

        group = form.addGroup('Mask Generation')
        group.addParam('density_percentage', IntParam,
                       label='Density percentage',
                       default=50,
                       validators=[GT(0)],
                       help='Percentage of voxels retained based on local density ranking; '
                            'lower values create stricter masks (keep fewer voxels)'
                       )
        group.addParam('patch_size', IntParam,
                       label='Patch size',
                       default=4,
                       validators=[GT(0)],
                       help='Local patch size used for max/std local filters; '
                            'larger values smooth detection of specimen regions; default works for typical pixel sizes'
                       )
        group.addParam('std_percentage', IntParam,
                       label='Std percentage',
                       default=50,
                       validators=[GT(0)],
                       help='Percentage retained based on local standard-deviation ranking; '
                            'lower values emphasize textured regions'
                       )
        group.addParam('z_crop', FloatParam,
                       label='Z crop',
                       default=0.2,
                       validators=[GT(0)],
                       help='Fraction of tomogram Z to crop from both ends; '
                            'masks out top and bottom 10% each when set to 0.2.'
                            ' Use to avoid sampling low-quality reconstruction edges.'
                       )


    # --------------------------- INSERT steps functions ----------------------
    def _insertAllSteps(self):
        self._initialize()

        self._insertFunctionStep(self.makeMaskStep, needsGPU=False)
        self._insertFunctionStep(self.createOutputStep, needsGPU=False)


    # -------------------------- STEPS functions ------------------------------
    def _initialize(self):
        inTomoSet = self.inTomos.get()
        self.tomosDict = {tomo.getTsId(): tomo.clone() for tomo in inTomoSet}
        

    def generateMaskStarFile(self) -> str:
        """Write the make_mask STAR file (RELION loop format) without external dependencies."""
        labels = ['rlnIndex',
                  'rlnDenoisedTomoName',
                  'rlnPixelSize']

        rows = []
        for idx, tomo in enumerate(self.tomosDict.values(), start=1):
            rows.append([idx,
                         tomo.getFileName(),
                         tomo.getSamplingRate()])

        starFile = self._newStarPath()
        with open(starFile, 'w') as f:
            f.write('\n# version 30001\n\ndata_\n\nloop_\n')
            for i, label in enumerate(labels, start=1):
                f.write(f'_{label} #{i}\n')
            for row in rows:
                f.write('\t'.join(str(v) for v in row) + '\n')
            f.write('\n')
        return starFile

    def makeMaskStep(self):
        logger.info(cyanStr(f' Make Mask step...'))

        self.generateMaskStarFile()
        try:
            args = self._generateArguments()
            Plugin.runIsonet2(self, args, useGpu=False)
        except Exception as e:
            logger.error(redStr(f'Make mask failed with the exception -> {e}'))
            logger.error(traceback.format_exc())


    def createOutputStep(self):
        logger.info(cyanStr(f' Creating the masks...'))

        outTomoMasks = self._createOutputSet()
        outTomoMasks.write()

        self._store()

        self._defineOutputs(**{self._possibleOutputs.masks.name: outTomoMasks})
        self._defineSourceRelation(self.inTomos , outTomoMasks)


    def _generateArguments(self) -> str:
        output_dir = self._getExtraPath()
        starFile = self._newStarPath()

        cmd = [
            'make_mask',
            f'--star_file {starFile}',
            f'--output_dir {output_dir}',
            f'--input_column rlnDenoisedTomoName',
            f'--patch_size {self.patch_size.get()}',
            f'--density_percentage {self.density_percentage.get()}',
            f'--std_percentage {self.std_percentage.get()}',
            f'--z_crop {self.z_crop.get()}',

        ]

        return ' '.join(cmd)

    def getTomoSet(self):
        return self._getInputTomoSet(PREDICT_PROT)


    def _createOutputSet(self) -> SetOfTomoMasks:
        maskFiles = sorted(glob.glob(self._getExtraPath('*_mask.mrc')))
        if not maskFiles:
            raise Exception('No masks were generated. Check the output log for more details.')


        outTomoMasks = SetOfTomoMasks.create(self._getPath(), template='tomomasks%s.sqlite')
        outTomoMasks.copyInfo(self.inTomos.get())

        for tomo in self.inTomos.get():
            tsId = tomo.getTsId()
            for maskFile in maskFiles:
                if f'_{tsId}_' in maskFile:
                    mask = TomoMask()
                    mask.copyInfo(tomo)
                    mask.setFileName(maskFile)
                    mask.setMRCSamplingRate()
                    outTomoMasks.append(mask)
                    break
        if outTomoMasks.getSize() == 0:
            raise Exception('None of the generated masks could be matched to the input tomograms.')

        return outTomoMasks
