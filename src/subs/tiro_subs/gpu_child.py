"""Keep device ownership in the model process until the OS closes that process."""
import json
import os
import runpy
import sys
import time
import traceback
from .supervision import DeviceLease


if __name__ == '__main__':
    lease = DeviceLease()
    last = [0.0]
    def waiting():
        now = time.monotonic()
        if now - last[0] >= 5:
            print(json.dumps({'event': 'gpu_wait', 'tick': now}), flush=True)
            last[0] = now
    code = 1
    try:
        lease.acquire(waiting=waiting)
        args = sys.argv[1:]
        while args and args[0] != '-m':
            if args[0] == '-u':
                args = args[1:]
            elif args[:2] == ['-X', 'utf8']:
                args = args[2:]
            else:
                raise ValueError(f'Unsupported GPU interpreter option: {args[0]}')
        if args[0] != '-m':
            raise ValueError('GPU entrypoint must be a Python module')
        module = args[1]
        sys.argv = [module] + args[2:]
        runpy.run_module(module, run_name='__main__', alter_sys=True)
        code = 0
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else (1 if exc.code else 0)
    except BaseException:
        traceback.print_exc()
    finally:
        # Never release the lease while model globals/native teardown can still run.
        # OS process exit releases both GPU allocations and the file lock.
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code)
