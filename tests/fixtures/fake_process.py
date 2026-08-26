import argparse
import subprocess
import sys
import time


parser = argparse.ArgumentParser()
parser.add_argument("mode", choices=["ok", "fail", "sleep", "spam", "child"])
parser.add_argument("--count", type=int, default=10)
args = parser.parse_args()

if args.mode == "ok":
    print("hello", flush=True)
    print("warning", file=sys.stderr, flush=True)
elif args.mode == "fail":
    print("fatal error", file=sys.stderr, flush=True)
    raise SystemExit(2)
elif args.mode == "spam":
    for index in range(args.count):
        print(f"line-{index}", flush=True)
    print("Cookie: secret_value", flush=True)
elif args.mode == "child":
    child = subprocess.Popen([sys.executable, __file__, "sleep"])
    print(child.pid, flush=True)
    time.sleep(60)
else:
    time.sleep(60)
