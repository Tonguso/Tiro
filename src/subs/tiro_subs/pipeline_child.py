"""Isolate model lifetime from the runner; exiting releases native GPU allocations."""
import sys
from . import pipeline


if __name__ == '__main__':
    sys.exit(pipeline.main())
