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
from enum import Enum
from typing import List

from isonet2 import Plugin
from isonet2.constants import CTF_NONE, CFP_MODE_CONSTANT_CLIP, UNET_MEDIUM, MAKE_MASK_PROT, \
    CTF_MODE_CHOICES, ARCH_CHOICES, LOSS_FUNC_CHOICES, CTF_NETWORK, CTF_WIENER, L2, NOISE_MODE_NONE, BATCH_AUTO
from isonet2.objects import Isonet2ModelIsonet2N2N
from isonet2.protocols.protocol_base import ProtIsonet2Base
from pyworkflow import BETA
from pyworkflow.protocol import PointerParam, BooleanParam, EnumParam, FloatParam, LEVEL_ADVANCED, GE, GT, StringParam, \
    IntParam, GPU_LIST, LE
from pyworkflow.utils import Message, cyanStr, removeBaseExt


logger = logging.getLogger(__name__)


class Outputobjects(Enum):
    model = Isonet2ModelIsonet2N2N


class ProtIsonet2Refine(ProtIsonet2Base):
    """Use refine for IsoNet2 missing-wedge correction (isonet2) or isonet2-n2n combined modes."""

    _label = 'Refine'
    _devStatus = BETA

    _possibleOutputs = Outputobjects

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

    # --------------------------- DEFINE param functions ----------------------
    def _defineParams(self, form):
        form.addSection(label=Message.LABEL_INPUT)
        form.addParam('inTomos', PointerParam,
                      pointerClass='SetOfTomograms',
                      label='Tomograms', important=True,
                      help='Input tomograms with odd-even to train isonet2.')
        form.addParam('inTomoMask', PointerParam,
                      pointerClass='SetOfTomoMasks',
                      allowsNull=True,
                      label='Mask (optional but recommended)', 
                      help='Input masks wto train isonet2.')
        form.addParam('inCTFs', PointerParam,
                        pointerClass='SetOfCTFTomoSeries',
                        label='CTFs', important=True,
                        help='Input CTFs to train isonet2.')
        
        form.addParam('pretrained_choice', BooleanParam,
                      label='Load pretrained model',
                      default=False,
                      help='Pretrained model to perform refinement. Its weights and metrics will be loaded. The '
                           'architecture (Training Parameters, advanced) must be the same as the one of the '
                           'pretrained model. The rest of the parameters are taken from this form.'
                      )
        form.addParam('pretrained_model', PointerParam,
                      pointerClass='Isonet2ModelN2N, Isonet2ModelIsonet2N2N',
                      label='Isonet pretrained model',
                      condition='pretrained_choice',
                      )

        form.addSection(label='CTF Correction')
        form.addParam('ctf_mode', EnumParam,
                      label='CTF mode',
                      choices=['None', 'phase_only', 'wiener', 'network'],
                      default=CTF_NONE,
                      display=EnumParam.DISPLAY_HLIST,
                      allowsNull=False,
                      help='CTF handling mode: "None", "phase_only", "wiener", or "network". '
                           '"None": No CTF correction. '
                           '"phase_only": Phase-only correction. '
                           '"wiener":Applies Wiener filter to network target.'
                           '"network": Applies CTF-shaped filter to network input. '
                      )
        form.addParam('isCTFflipped', BooleanParam,
                      label='Is the input already phase-flipped?',
                      default=False,
                      condition='ctf_mode != 0',
                      help='Check this ONLY if CTF phase correction has already been '
                           'applied upstream. If disabled, the next option will appear to decide whether the phase-flip '
                           'should be done here during training.'
                      )
        form.addParam('do_phaseflip_input', BooleanParam,
                      label='Apply phase-flip during training?',
                      default=True,
                      condition='ctf_mode != 0 and not isCTFflipped',
                      help='Only shown when the input is NOT already phase-flipped. '
                           'If enabled, training corrects the CTF sign on the input '
                           'volumes before feeding the network'
                      )
        form.addParam('clip_first_peak_mode', EnumParam,
                      label='Clip first peak mode',
                      choices=['none', 'constant clip', 'negative sine', 'cosine'],
                      default=CFP_MODE_CONSTANT_CLIP,
                      display=EnumParam.DISPLAY_HLIST,
                      condition=f'ctf_mode == {CTF_NETWORK} or ctf_mode == {CTF_WIENER}',
                      help='Controls attenuation of overrepresented very-low-frequency CTF peak.'
                           'Options "negative sine" and "cosine" might increase low-resolution contrast.'
                      )
        form.addParam('b_factor', FloatParam,
                      label='B-factor',
                      default=0,
                      condition=f'ctf_mode == {CTF_NETWORK} or ctf_mode == {CTF_WIENER}',
                      help='B-factor applied during training/prediction to boost high-frequency content. '
                           'For cellular tomograms we recommend a b-factor of 0. For isolated samples, '
                           'you can use a b-factor from 200–300. '
                      )
        group = form.addGroup('CTF Deconvolution',
                              condition='ctf_mode == 2',
                              expertLevel=LEVEL_ADVANCED
                              )
        group.addParam('ctf_deconvolution', BooleanParam,
                       label='Apply CTF Deconvolution',
                       default=False
                       )
        group.addParam('snr_falloff', FloatParam,
                       label='SNR falloff',
                       default=0,
                       validators=[GE(0)],
                       condition='ctf_deconvolution',
                       help='Controls frequency-dependent SNR attenuation applied during deconvolution; '
                            'larger values reduce high-frequency contribution more aggressively.'
                       )
        group.addParam('deconv_strength', FloatParam,
                       label='Deconvolution strength',
                       default=1.0,
                       validators=[GT(0)],
                       condition='ctf_deconvolution',
                       help='Scalar multiplier for deconvolution strength; increasing this emphasizes correction '
                            'and low-frequency recovery.'
                       )
        group.addParam('highpass_nyquist', FloatParam,
                       label='Highpass Nyquist',
                       default=0.02,
                       condition='ctf_deconvolution',
                       help='Fraction of the Nyquist used as a very-low-frequency high-pass cutoff; use to remove '
                            'large-scale intensity gradients and drift.'
                       )

        form.addSection(label='Training Parameters')
        form.addParam('arch', EnumParam,
                      label='Architecture',
                      choices=['unet-small', 'unet-medium', 'unet-large'],
                      default=UNET_MEDIUM,
                      display=EnumParam.DISPLAY_HLIST,
                      expertLevel=LEVEL_ADVANCED,
                      help='Network architecture (e.g., unet-small, unet-medium, unet-large). '
                           'Determines model capacity and VRAM requirements.'
                      )
        form.addParam('batch_mode', EnumParam,
                      label='Batch size selection',
                      choices=['auto', 'manual'],
                      default=BATCH_AUTO,
                      help='Number of subtomograms per optimization step; if "auto", this is automatically determined '
                           'by multiplying the number of available GPUs by 2.'
                           'If the number of GPUs is 1, batch size is 4. '
                           'If "manual", set the value yourself.'
                      )
        form.addParam('batch_size', StringParam,
                      label='Batch size',
                      condition=f'batch_mode != {BATCH_AUTO}',
                      allowsNull=False,
                      help='Total subtomograms per optimization step, across all GPUs.'
                      )
        form.addParam('cube_size', IntParam,
                      label='Cube size',
                      default=96,
                      help='Size in voxels of training subvolumes. '
                           'Must be compatible with the network (divisible by the network downsampling factors).'
                      )
        form.addParam('epochs', IntParam,
                      label='Epochs',
                      default=50,
                      validators=[GT(0)],
                      help='Number of training epochs.'
                      )
        form.addParam('learning_rate', FloatParam,
                      label='Learning rate',
                      default=3e-4,
                      expertLevel=LEVEL_ADVANCED,
                      validators=[GT(0)],
                      help='Initial learning rate.'
                      )
        form.addParam('learning_rate_min', FloatParam,
                      label='Minimum learning rate',
                      default=3e-4,
                      expertLevel=LEVEL_ADVANCED,
                      validators=[GT(0)],
                      help='Minimum learning rate for scheduler.'
                      )
        form.addParam('loss_func', EnumParam,
                      label='Loss function',
                      choices=['L1', 'HUBER', 'L2'],
                      default=L2,
                      expertLevel=LEVEL_ADVANCED,
                      help='Loss function to use for training: L1, Huber, L2.'
                      )
        form.addParam('mixed_precision', BooleanParam,
                      label='Use mixed precision?',
                      default=True,
                      expertLevel=LEVEL_ADVANCED,
                      help='If set to "Yes", float16/mixed precision to reduce VRAM and speed up training is used.'
                      )
        # exposed only whent the methos is isonet2
        # form.addParam('noise_mode', EnumParam,
        #               label='Noise mode',
        #               choices=['nofilter','ramp','hamming'],
        #               default=NOISE_MODE_NONE,
        #               expertLevel=LEVEL_ADVANCED,
        #               help='Controls filter applied when generating synthetic noise (None, ramp, hamming).'
        #               )
        # form.addParam('noise_level', IntParam,
        #               label='Noise level',
        #               default=0,
        #               validators=[GE(0)],
        #               expertLevel=LEVEL_ADVANCED,
        #               help='Adds artificial noise during training.'
        #               )

        mw = form.addGroup('Missing wedge')
        mw.addParam('random_rot_weight', FloatParam,
                      label='Random rotation weight',
                      default=0.2,
                      validators=[GE(0), LE(1)],
                      help='Percentage of rotations applied as random augmentation.'
                      )
        mw.addParam('mw_weight', FloatParam,
                       label='Missing wedge loss weight',
                       default=-1,
                       help='Weight for missing wedge loss. Higher values correspond to stronger '
                            'emphasis on missing wedge regions. Default: -1 (disabled). ')

        check = form.addGroup('Checkpoints & preview')
        check.addParam('save_interval', IntParam,
                       label='Save interval (epochs)',
                       default=10,
                       validators=[GT(0)],
                       help='Interval to save model checkpoints.'
                       )
        check.addParam('with_preview', BooleanParam,
                       label='Preview during training?',
                       default=False,
                       help='Run prediction every saved interval.'
                       )
        check.addParam('prev_tomo_idx', StringParam,
                       label='Preview tomogram index(es)',
                       condition='with_preview',
                       default=1,
                       help='If set, automatically predict only the tomograms listed by these indices '
                            '(e.g., "1,2,4" or "5-10,15,16")'
                       )

        form.addHidden(GPU_LIST, StringParam,
                       default='0',
                       label="Choose GPU IDs",
                       help=""
                       )
        form.addParallelSection(threads=8, mpi=0)

    # --------------------------- INSERT steps functions ----------------------
    def _insertAllSteps(self):
        self._initialize()
        self._insertFunctionStep(self.refineStep, needsGPU=True)
        self._insertFunctionStep(self.createOutputStep, needsGPU=False)

    # -------------------------- STEPS functions ------------------------------
    def _initialize(self):
        inTomoSet = self.inTomos.get()
        inCtfSet = self.inCTFs.get()
        inMaskSet = self.inTomoMask.get() if self.inTomoMask.hasValue() else None

        # tsIds of each input (masks only if provided)
        tsIdsByInput = {'tomograms': set(inTomoSet.getTSIds()),
                        'CTFs': set(inCtfSet.getTSIds())}
        if inMaskSet is not None:
            tsIdsByInput['masks'] = set(inMaskSet.getTSIds())

        # Common elements: present in every input. Non-matching: present in some but not all
        allSets = list(tsIdsByInput.values())
        matchingTsIds = set.intersection(*allSets)
        nonMatchingTsIds = set.union(*allSets) - matchingTsIds

        if not matchingTsIds:
            raise Exception(f'No matching tsIds were found among the given sets of {", ".join(tsIdsByInput)}.')
        if nonMatchingTsIds:
            details = '; '.join(f'missing in {name}: {sorted(nonMatchingTsIds - ids)}'
                                for name, ids in tsIdsByInput.items() if nonMatchingTsIds - ids)
            msg = f'Some non-matching tsIds were found and will be skipped -> {details}'
            self.nonMatchingTsIdsMsg.set(msg)
            logger.info(cyanStr(msg))
            self._store(self.nonMatchingTsIdsMsg)

        self.tomosDict = {tomo.getTsId(): tomo.clone() for tomo in inTomoSet if tomo.getTsId() in matchingTsIds}
        self.defocusDict = {ctf.getTsId(): self._getDefocusClosestToZeroTilt(ctf)
                            for ctf in inCtfSet if ctf.getTsId() in matchingTsIds}
        self.maskDict = {}
        if inMaskSet is not None:
            self.maskDict = {mask.getTsId(): mask.clone() for mask in inMaskSet if mask.getTsId() in matchingTsIds}

    def generateRefineStarFile(self) -> str:
        """Write the refine STAR file (RELION loop format) without external dependencies.
        The method is isonet2-n2n, so the half maps are used as input (--input_column is ignored).
        If masks are provided, the rlnMaskName column is added."""
        withMask = self.inTomoMask.hasValue()
        nTomos = len(self.tomosDict)
        nSubtomos = int(3000 / nTomos)

        labels = ['rlnIndex',
                  'rlnTomoReconstructedTomogramHalf1',
                  'rlnTomoReconstructedTomogramHalf2',
                  'rlnPixelSize',
                  'rlnDefocus',
                  'rlnVoltage',
                  'rlnSphericalAberration',
                  'rlnAmplitudeContrast',
                  'rlnTiltMin',
                  'rlnTiltMax',
                  'rlnNumberSubtomo']
        if withMask:
            labels.append('rlnMaskName')

        rows = []
        for idx, (tsId, tomo) in enumerate(self.tomosDict.items(), start=1):
            acq = tomo.getAcquisition()
            halfMaps = tomo.getHalfMaps(asList=True)
            if not halfMaps or len(halfMaps) != 2:
                raise Exception(f'Tomogram {tsId} does not have exactly two half maps (odd/even).')
            half1, half2 = halfMaps

            row = [idx, half1, half2,
                   tomo.getSamplingRate(),
                   self.defocusDict[tsId],
                   acq.getVoltage(),
                   acq.getSphericalAberration(),
                   acq.getAmplitudeContrast(),
                   acq.getAngleMin(),
                   acq.getAngleMax(),
                   nSubtomos]
            if withMask:
                row.append(self.maskDict[tsId].getFileName())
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

    def refineStep(self):
        logger.info(cyanStr(f' Refine step...'))
        self.generateRefineStarFile()
        args = self._generateArguments()
        Plugin.runIsonet2(self, args, useGpu=True)

    def createOutputStep(self):
        modelFiles = sorted(glob.glob(self._getExtraPath('*_full.pt')), reverse=True)
        if not modelFiles:
            raise Exception('No model was generated by the refine. Check the output log for more details.')

        for modelFile in modelFiles:
            model = Isonet2ModelIsonet2N2N(model_file=modelFile)
            modelEpoch = removeBaseExt(modelFile).replace(
                f'network_isonet2-n2n_{ARCH_CHOICES[self.arch.get()]}_{self.cube_size.get()}_', '')
            self._defineOutputs(**{Outputobjects.model.name + f'_{modelEpoch}': model})
            self._defineSourceRelation(self.inTomos, model)
            self._defineSourceRelation(self.inCTFs, model)
            if self.inTomoMask.hasValue():
                self._defineSourceRelation(self.inTomoMask, model)
            if self.pretrained_choice.get():
                self._defineSourceRelation(self.pretrained_model, model)
        self._store()

    # -------------------------- UTILS functions ------------------------------

    def _generateArguments(self) -> str:
        output_dir = self._getExtraPath()
        starFile = self._newStarPath()
        gpu = ','.join([str(el) for el in self.getGpuList()])
        pretrained_model = self.pretrained_model.get()
        ctf_mode = self.ctf_mode.get()

        cmd = [
            'refine',
            f'--star_file {starFile}',
            f'--output_dir {output_dir}',
            f'--gpuID "[{gpu}]"',
            f'--cube_size {self.cube_size.get()}',
            f'--epochs {self.epochs.get()}',
            f'--save_interval {self.save_interval.get()}',
            f'--learning_rate {self.learning_rate.get()}',
            f'--CTF_mode {CTF_MODE_CHOICES[self.ctf_mode.get()]}',
            f'--bfactor {self.b_factor.get()}',
            f'--learning_rate_min {self.learning_rate_min.get()}',
            f'--ncpus {self.numberOfThreads.get()}',
            f'--mixed_precision {self.mixed_precision.get()}',
            f'--arch {ARCH_CHOICES[self.arch.get()]}',
            f'--loss_func {LOSS_FUNC_CHOICES[self.loss_func.get()]}',
            f'--with_preview {self.with_preview.get()}',
            f'--method isonet2-n2n',
            # f'--noise_level {self.noise_level.get()}',
            # f'--noise_mode {self.noise_mode.get()}',
            f'--random_rot_weight {self.random_rot_weight.get()}'
        ]
        if self.batch_mode.get() == BATCH_AUTO:
            cmd.append('--batch_size auto')
        else:
            cmd.append(f'--batch_size {self.batch_size.get()}')

        if not ctf_mode == CTF_NONE:
            cmd.append(f'--isCTFflipped {self.isCTFflipped.get()}')
            if self.isCTFflipped.get():
                # The input is already flipped: store in the model that it must never be flipped again
                cmd.append('--do_phaseflip_input False')
            else:
                cmd.append(f'--do_phaseflip_input {self.do_phaseflip_input.get()}')

            if ctf_mode == CTF_NETWORK:
                cmd.append(f'--clip_first_peak_mode {self.clip_first_peak_mode.get()}')

            if ctf_mode == CTF_WIENER:
                if self.ctf_deconvolution.get():
                    cmd.append(f'--snrfalloff {self.snr_falloff.get()}')
                    cmd.append(f'--deconvstrength {self.deconv_strength.get()}')
                    cmd.append(f'--highpassnyquist {self.highpass_nyquist.get()}')

        if self.pretrained_choice.get():
            pretrainedPath = self._getPretrainedModelIsonet2N2NPath(pretrained_model)
            cmd.append(f'--pretrained_model {pretrainedPath}')

        if self.with_preview.get():
            cmd.append(f'--prev_tomo_idx {self.prev_tomo_idx.get()}')

        if self.mw_weight.get() > 0:
            cmd.append(f'--mw_weight {self.mw_weight.get()}')

        return ' '.join(cmd)

    # --------------------------- INFO functions ------------------------------

    def _validate(self) -> List[str]:
        valmsg = self._validatePretrainedArch()
        cube_size = self.cube_size.get()
        lr = self.learning_rate.get()
        lr_min = self.learning_rate_min.get()
        save_interval = self.save_interval.get()
        epochs = self.epochs.get()
        highpass = self.highpass_nyquist.get()

        if cube_size < 64 or cube_size % 16 != 0:
            valmsg.append('Cube size must be higher than 64 and a multiple of 16.')

        if lr_min > lr:
            valmsg.append('Minimum learning rate must be lower than the initial learning rate.')

        if save_interval > epochs:
            valmsg.append('Save interval cannot be greater than the total number of epochs.')

        if not (0 <= highpass < 1):
            valmsg.append('Highpass Nyquist must be between 0 and 1.')

        if self.ctf_mode.get() != CTF_NONE:
            if not self.isCTFflipped.get() and not self.do_phaseflip_input.get():
                valmsg.append(
                    "CTF phase correction is fully disabled: 'already phase-flipped' "
                    "is off and 'apply phase-flip during training' is also off. With "
                    "CTF mode = None, the CTF sign will never be corrected."
                )

        return valmsg
