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
import traceback
from os.path import join, exists
from typing import List, Optional
from isonet2 import Plugin
from isonet2.constants import IN_TOMOS, IN_CTF_SET, IN_TS_SET, TOMO_MASKS, MASK_SUFFIX, ODD_SUFFIX, MRC_EXT, \
    EVEN_SUFFIX, ODD_DIR, EVEN_DIR, MASKS_DIR, TOMOGRAMS_STAR
from isonet2.protocols.protocol_base import ProtIsonet2Base
from pyworkflow import BETA
from pyworkflow.object import String
from pyworkflow.protocol import PointerParam
from pyworkflow.utils import Message, cyanStr, yellowStr, makePath, redStr
from tomo.objects import TiltSeries, CTFTomoSeries, SetOfTomoMasks, TomoAcquisition, TiltImage
from tomo.utils import getTsIdsIntersection, getTsIdsDicts, check_sr_and_size, convertOrLink

logger = logging.getLogger(__name__)


class ProtIsonet2PrepareData(ProtIsonet2Base):
    """Generate the data in the format specified by IsoNet2."""

    _label = 'prepare data'
    _devStatus = BETA

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.samplingRate = -1
        self.tsDict = {}
        self.tomoDict = {}
        self.ctfDict = {}
        self.tomoMaskDict = {}
        self.failedTsIds = []
        self.tsIdList = String()
        self._tomoFile = String()

    # --------------------------- DEFINE param functions ----------------------
    def _defineParams(self, form):
        form.addSection(label=Message.LABEL_INPUT)
        form.addParam(IN_TOMOS, PointerParam,
                      pointerClass='SetOfTomograms',
                      important=True,
                      label='Tomograms')

        form.addParam(IN_CTF_SET, PointerParam,
                      pointerClass='SetOfCTFTomoSeries',
                      label="CTF tomo series",
                      important=True)

        form.addParam(IN_TS_SET, PointerParam,
                      pointerClass='SetOfTiltSeries',
                      important=True,
                      label='Tilt-series',
                      help='Used to get the tilt angles.')

        form.addParam(TOMO_MASKS, PointerParam,
                      pointerClass=SetOfTomoMasks,
                      label='Tomogram masks (segmentations, opt.)',
                      allowsNull=True,
                      help="Here you can provide a set of masks for matching with dimensions (in pixels) "
                           "equal to the tomogram."
                      )

    # --------------------------- INSERT steps functions ----------------------
    def _insertAllSteps(self):
        self._initialize()
        pidList = []
        for tsId in self.tomoDict.keys():
            cInputId = self._insertFunctionStep(self.convertInputStep, tsId,
                                                prerequisites=[],
                                                needsGPU=False)
            pidList.append(cInputId)

        runId = self._insertFunctionStep(self.runPrepareDataStep,
                                         prerequisites=pidList,
                                         needsGPU=False)
        self._insertFunctionStep(self.validateExecutionStep,
                                 prerequisites=runId,
                                 needsGPU=False)

    # -------------------------- STEPS functions ------------------------------
    def _initialize(self):
        tsSet = self._getFormAttrib(IN_TS_SET)
        tomoSet = self._getFormAttrib(IN_TOMOS)
        ctfSet = self._getFormAttrib(IN_CTF_SET)
        tomoMasks = self._getFormAttrib(TOMO_MASKS)
        self.samplingRate = tomoSet.getSamplingRate()

        if tomoMasks:
            presentTsIds = getTsIdsIntersection(tsSet, tomoSet, ctfSet, tomoMasks)
            self.tsDict, self.tomoDict, self.ctfDict, self.tomoMaskDict = (
                getTsIdsDicts(tsSet, tomoSet, ctfSet, tomoMasks, present_ts_ids=presentTsIds))
        else:
            presentTsIds = getTsIdsIntersection(tsSet, tomoSet, ctfSet)

            self.tsDict, self.tomoDict, self.ctfDict = (
                getTsIdsDicts(tsSet, tomoSet, ctfSet, present_ts_ids=presentTsIds))
        self.makeDirs()

    def convertInputStep(self, tsId: str):
        logger.info(cyanStr(f'tsId = {tsId}: converting the inputs...'))


        try:
            tomo = self.tomoDict[tsId]
            # TomoMask
            if self.tomoMaskDict:
                tomomask = self.tomoMaskDict[tsId]
                msg = check_sr_and_size(tomo, tomomask)
                if msg:
                    self.failedTsIds.append(tsId)
                    logger.info(yellowStr(f'tsId = {tsId} -> {msg}'))
                    return

                inTomoMaskFile = tomomask.getFileName()
                outTomoMaskFile = self._getConvertedOrLinkedNameMask(tsId)
                convertOrLink(inTomoMaskFile, outTomoMaskFile, samplingRate=self.samplingRate)

            # Odd / Even tomograms
            evenFName, oddFNme = sorted(tomo.getHalfMaps(asList=True))
            outTomoFileEven = self._getConvertedOrLinkedNameEven(tsId)  # Tomos are
            convertOrLink(evenFName, outTomoFileEven, samplingRate=self.samplingRate)
            outTomoFileOdd = self._getConvertedOrLinkedNameOdd(tsId)  # Tomos are
            convertOrLink(oddFNme, outTomoFileOdd, samplingRate=self.samplingRate)

            # TODO: check the impact of the parameters angle min and max, and if it is worthy to
            # deal with excluded views up to this point or not

        except Exception as e:
            self.failedTsIds.append(tsId)
            logger.error(redStr(f'tsId = {tsId} -> input conversion failed with the exception -> {e}'))
            logger.error(traceback.format_exc())

    def runPrepareDataStep(self):
        logger.info(cyanStr(f"Preparing the data...'"))

        tsSet = self._getFormAttrib(IN_TS_SET)
        acq = tsSet.getAcquisition()
        args = self._genPrepareStarCmd(acq)
        Plugin.runIsonet2(self, args, useGpu=False)

    def validateExecutionStep(self):
        tomoStarFile = self._getTomosStarName()
        if not exists(tomoStarFile):
            raise Exception(f'Tomo star file {tomoStarFile} was not generated.')
        self.setTomoSStarFile(tomoStarFile)
        tsIds = [tsId for tsId in self.tsDict.keys() if tsId not in self.failedTsIds]
        self.tsIdList.set(' '.join(tsIds))
        self._store()


    # -------------------------- UTILS functions ------------------------------
    def _genPrepareStarCmd(self, acq: TomoAcquisition) -> str:
        cmd = [
            'prepare_star',
            f'--even {self._getEvenDir()}',
            f'--odd {self._getOddDir()}',
            f'--star_name {self._getTomosStarName()}',
            f'--pixel_size {self.samplingRate}',
            f'--defocus "{self._genZeroTiltDefocusList()}"',
            f'--cs {acq.getSphericalAberration()}',
            f'--voltage {acq.getVoltage()}',
            f'--ac {acq.getAmplitudeContrast()}',
            f'--tilt_min {acq.getAngleMin()}',
            f'--tilt_max {acq.getAngleMax()}',
            # '--create_average True'
        ]
        if self.tomoMaskDict:
            cmd += [f'--mask_folder {self._getMasksDir()}']
        return ' '.join(cmd)

    def makeDirs(self) -> None:
        dirList = [
            self._getOddDir(),
            self._getEvenDir(),
        ]
        if self.tomoMaskDict:
            dirList.append(self._getMasksDir())
        makePath(*dirList)

    def _getSortedTsIds(self) -> List[str]:
        """IsoNet2 pairs the even, odd and mask files, and the defocus values, by the position of each file in its
        sorted folder. That order may differ from the order of the tsIds, e.g. Position_11_3_even.mrc goes before
        Position_11_even.mrc."""
        tsIds = [tsId for tsId in self.tsDict if exists(self._getConvertedOrLinkedNameEven(tsId))]
        sortedTsIds = sorted(tsIds, key=self._getConvertedOrLinkedNameEven)
        nameFuncs = [self._getConvertedOrLinkedNameOdd]
        if self.tomoMaskDict:
            nameFuncs.append(self._getConvertedOrLinkedNameMask)
        for nameFunc in nameFuncs:
            if sorted(tsIds, key=nameFunc) != sortedTsIds:
                raise Exception('The even, odd and mask files are not sorted equally because of the tsIds, so IsoNet2 '
                                'would mix different tomograms. Please rename the tilt-series.')
        return sortedTsIds

    def _genZeroTiltDefocusList(self) -> List[float]:
        defocusList = []
        for tsId in self._getSortedTsIds():
            ts = self.tsDict[tsId]
            ctf = self.ctfDict[tsId]
            defocusVal = self._getZeroTiltDefocus(ts, ctf)
            defocusList.append(defocusVal)

        return defocusList

    @staticmethod
    def _getZeroTiltDefocus(ts: TiltSeries, ctf: CTFTomoSeries) -> float:
        tiltAnglesSorted = []
        acqOrdersSorted = []
        for ti in ts.iterItems(orderBy=TiltImage.TILT_ANGLE_FIELD):
            tiltAnglesSorted.append(abs(ti.getTiltAngle()))
            acqOrdersSorted.append(ti.getAcquisitionOrder())

        minTiltAngle = min(tiltAnglesSorted)
        # Index of the zero tilt-angle
        minTiltAngleIndex = tiltAnglesSorted.index(minTiltAngle)
        # Acq order index in tilt-image list that corresponds to the zero tilt angle
        zeroTiltAcqOrder = acqOrdersSorted[minTiltAngleIndex]

        acqOrders = []
        ctfMeanDefocus = []
        for ctfTomo in ctf.iterItems():
            acqOrders.append(ctfTomo.getAcquisitionOrder())
            ctfMeanDefocus.append((ctfTomo.getDefocusU() + ctfTomo.getDefocusV()) / 2)

        # Acq order index in ctfTomo list that corresponds to the zero tilt
        ctfZeroTiltAcqOrderIndex = acqOrders.index(zeroTiltAcqOrder)
        # Mean defocus of the ctfTomo that corresponds to the zero tilt-angle (via common field acqOrder
        # between tilt-images and ctfTomos)
        zeroTiltDefocus = ctfMeanDefocus[ctfZeroTiltAcqOrderIndex]
        return zeroTiltDefocus


    def _getConvertedOrLinkedNameOdd(self, tsId: str) -> str:
        return join(self._getOddDir(), f'{tsId}{ODD_SUFFIX}{MRC_EXT}')

    def _getConvertedOrLinkedNameEven(self, tsId: str) -> str:
        return join(self._getEvenDir(), f'{tsId}{EVEN_SUFFIX}{MRC_EXT}')

    def _getConvertedOrLinkedNameMask(self, tsId: str) -> str:
        return join(self._getMasksDir(), f'{tsId}{MASK_SUFFIX}{MRC_EXT}')

    def _getOddDir(self) -> str:
        return self._getExtraPath(ODD_DIR)

    def _getEvenDir(self) -> str:
        return self._getExtraPath(EVEN_DIR)

    def _getMasksDir(self) -> str:
        return self._getExtraPath(MASKS_DIR)

    def getTomoSet(self):
        return self._getFormAttrib(IN_TOMOS)



    # -------------------------- INFO functions ------------------------------
    def _validate(self) -> List[str]:
        errors = []
        inTomos = self._getFormAttrib(IN_TOMOS)
        if not inTomos.hasOddEven():
            errors.append('The even/odd tomograms cannot be found '
                          'in the metadata of the introduced tomograms.')

        if inTomos.ctfCorrected():
            errors.append('The tomograms have already CTF corrected. Isonet2 its prepared to work with no-corrected '
                          'CTF tomograms.')
        return errors
