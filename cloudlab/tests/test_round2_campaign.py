from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import venv

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'agent-executor'))
from round2_campaign import plot_interpreter


class PlotInterpreterTests(unittest.TestCase):
    def test_venv_symlink_keeps_its_own_prefix(self):
        with tempfile.TemporaryDirectory() as directory:
            environment=Path(directory)/'plot-env';venv.EnvBuilder(with_pip=False,symlinks=True).create(environment)
            executable=plot_interpreter(environment/'bin/python')
            output=subprocess.check_output([str(executable),'-c','import sys;print(sys.prefix)'],text=True).strip()
            self.assertEqual(Path(output),environment)
            self.assertNotEqual(executable,executable.resolve())


if __name__=='__main__':unittest.main()
