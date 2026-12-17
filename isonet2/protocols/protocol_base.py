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
from os.path import basename, splitext
from typing import Union, Optional, List

from isonet2.constants import PREPARE_DATA_PROT, TOMOGRAMS_STAR, ARCH_CHOICES
from isonet2.objects import Isonet2ModelN2N, Isonet2ModelIsonet2N2N
from pwem.protocols import EMProtocol
from pyworkflow.object import Pointer, String
from pyworkflow.utils import copyFile
from tomo.objects import SetOfTomograms, SetOfTiltSeries, SetOfCTFTomoSeries


class ProtIsonet2Base(EMProtocol):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._tomoFile = String()
        self.tsIdList = String()
        self.nonMatchingTsIdsMsg = String()
        self.tomosDict = None
        self.ctfDict = None
        self.defocusDict = None 

        

    @staticmethod
    def _checkUniqueNames(filesDict: dict) -> None:
        """IsoNet2 names its results after the input file, without the folder. Thus, two input files with the same
        name would overwrite each other."""
        names = {}
        for tsId, fileName in filesDict.items():
            names.setdefault(splitext(basename(fileName))[0], []).append(tsId)
        repeated = {name: tsIds for name, tsIds in names.items() if len(tsIds) > 1}
        if repeated:
            raise Exception(f'Some tomograms have the same file name, so their results would be overwritten: {repeated}')

    def _validatePretrainedArch(self) -> List[str]:
        """IsoNet2 loads the network of the pretrained model, but labels the new model with the architecture of the
        form. If they are different, it fails when loading the new model. The architecture is part of the model file
        name: network_{method}_{arch}_{cube size}_[epoch{n}_]full.pt"""
        model = self.pretrained_model.get() if self.pretrained_choice.get() else None
        if model is None:
            return []
        formArch = ARCH_CHOICES[self.arch.get()]
        modelName = basename(model.getPath())
        modelArch = next((arch for arch in ARCH_CHOICES if f'_{arch}_' in modelName), None)
        if modelArch is None or modelArch == formArch:
            return []
        return [f'The architecture ({formArch}) must be the same as the one of the pretrained model ({modelArch}).']

    def getTsIdList(self) -> List[str]:
        return self.tsIdList.get().split(' ')

    def _copyTsIdList(self, inProtocol) -> None:
        self.tsIdList.set(inProtocol.tsIdList.get())
        self._store(self.tsIdList)

    def _getInputTomoSet(self, inProtocol):
        return self._getFormAttrib(inProtocol).getTomoSet()

    def _getFormAttrib(self, attribName: str, returnPointer: bool = False) -> Optional[Union[SetOfTiltSeries,
    SetOfTomograms, SetOfCTFTomoSeries, Pointer]]:
        inTsPointer = getattr(self, attribName, None)
        if not inTsPointer:
            return None
        else:
            return inTsPointer if returnPointer else inTsPointer.get()

    def _getStarFile(self, protocol: str = PREPARE_DATA_PROT) -> str:
        protPrepare = self._getFormAttrib(protocol)
        return protPrepare.getTomoStarFile()

    def _newStarPath(self) -> str:
        return self._getExtraPath('inTomograms.star')

    def _copyStar(self, protocol: str = PREPARE_DATA_PROT):
        sourceStar = self._getStarFile(protocol)
        destinationStar = self._newStarPath()
        copyFile(sourceStar, destinationStar)

    def getTomoStarFile(self) -> str:
        return self._tomoFile.get()

    def _getTomosStarName(self) -> str:
        return self._getExtraPath(TOMOGRAMS_STAR)

    def setTomoSStarFile(self, val: str) -> None:
        self._tomoFile.set(val)

    def _getPretrainedModelN2NPath(self, pretrained_model: Isonet2ModelN2N):
        return pretrained_model.getPath()

    def _getPretrainedModelIsonet2N2NPath(self, pretrained_model: Isonet2ModelIsonet2N2N):
        return pretrained_model.getPath()

    def _getDefocusClosestToZeroTilt(self, ctfSeries) -> float:
        ts = ctfSeries.getTiltSeries()
        tiltByAcqOrder = {ti.getAcquisitionOrder(): ti.getTiltAngle()
                        for ti in ts.iterItems() if ti.isEnabled()}

        bestCtf, bestTilt = None, None
        for ctf in ctfSeries.iterItems():
            if not ctf.isEnabled():
                continue
            tilt = tiltByAcqOrder.get(ctf.getAcquisitionOrder())
            if tilt is None:
                continue
            if bestTilt is None or abs(tilt) < abs(bestTilt):
                bestCtf, bestTilt = ctf.clone(), tilt   # clone: iterItems reuses the same object

        if bestCtf is None:
            raise Exception(f'No matching CTF/tilt image found for {ctfSeries.getTsId()}')
        return 0.5 * (bestCtf.getDefocusU() + bestCtf.getDefocusV())

