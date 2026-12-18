import contextlib
import io
import unittest
from strader_fno.cli import main


class CliStartupTests(unittest.TestCase):
    def test_help_constructs_every_parser_without_percent_formatting_errors(self):
        output=io.StringIO()
        with contextlib.redirect_stdout(output):
            with self.assertRaises(SystemExit) as caught:
                main(['--help'])
        self.assertEqual(0,caught.exception.code)
        self.assertIn('call-report',output.getvalue())
