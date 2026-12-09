from pwem import EMObject
import pyworkflow.object as pwobj

class Isonet2ModelN2N(EMObject):
    def __init__(self, model_file=None, **kwargs):
        EMObject.__init__(self, **kwargs)
        self._model_file = pwobj.String(model_file)

    def getPath(self):
        return self._model_file.get()

    def __str__(self):
        return f'Isonet2 Model {self.getPath()}'


class Isonet2ModelIsonet2N2N(EMObject):
    def __init__(self, model_file=None, **kwargs):
        EMObject.__init__(self, **kwargs)
        self._model_file = pwobj.String(model_file)

    def getPath(self):
        return self._model_file.get()

    def __str__(self):
        return f'Isonet2 Model {self.getPath()}'