"""Explicit-layout real-model entry; shares run_ax ownership and quality checks."""
import sys
from run_ax import main

if __name__ == '__main__':
    main([*sys.argv[1:], '--real'])
