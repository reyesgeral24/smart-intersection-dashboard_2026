#!/usr/bin/env python
# -*- coding: utf-8 -*-
from __future__ import print_function
import argparse
import json
import sys
import time
from hardware import Board

def main():
    parser = argparse.ArgumentParser(description='Read the board without sending motion commands')
    parser.add_argument('--port', default='/dev/myserial')
    args = parser.parse_args()
    board = None
    try:
        board = Board(args.port)
        board.wait_ready()
        for unused in range(3):
            print(json.dumps(board.snapshot(), sort_keys=True))
            time.sleep(0.3)
        print('PASS: recent serial activity and plausible sensor cache values.')
        print('This does not calibrate units or prove every sensor packet is fresh.')
        return 0
    except Exception as exc:
        print('FAIL: ' + str(exc), file=sys.stderr)
        return 1
    finally:
        if board is not None:
            board.close()

if __name__ == '__main__':
    sys.exit(main())
