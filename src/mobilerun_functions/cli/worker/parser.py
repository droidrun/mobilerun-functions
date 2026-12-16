"""Argument parser for the hosted worker."""

import argparse
import sys
from typing import NoReturn


class WorkerParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(64, f"{self.prog}: error: {message}\n")
