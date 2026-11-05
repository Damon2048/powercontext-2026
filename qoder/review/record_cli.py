"""Record a real noninteractive CLI process as an asciicast v2 terminal video.

Usage: python review/record_cli.py output.cast -- command arg ...
The child runs on a real pseudo-terminal. Output is recorded as received, with
monotonic elapsed times; this does not synthesize an application conversation.
"""
import codecs
import fcntl
import json
import os
from pathlib import Path
import pty
import shlex
import struct
import subprocess
import sys
import termios
import time

destination = Path(sys.argv[1])
command = sys.argv[2:]
if command and command[0] == "--":
    command = command[1:]
if not command:
    raise SystemExit("A CLI command is required")
destination.parent.mkdir(parents=True, exist_ok=True)
master, slave = pty.openpty()
fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 32, 110, 0, 0))
environment = dict(os.environ, TERM="xterm-256color")
started = time.monotonic()
decoder = codecs.getincrementaldecoder("utf-8")("replace")
try:
    with destination.open("w", encoding="utf-8") as output:
        output.write(json.dumps({
            "version": 2, "width": 110, "height": 32, "timestamp": int(time.time()),
            "command": shlex.join(command), "title": "Qoder CN CLI - Q7 actual run",
            "env": {"TERM": "xterm-256color"},
        }, ensure_ascii=False) + "\n")
        prelude = "$ " + shlex.join(command) + "\r\n"
        output.write(json.dumps([0.0, "o", prelude], ensure_ascii=False) + "\n")
        output.flush()
        sys.stdout.write(prelude)
        sys.stdout.flush()
        process = subprocess.Popen(command, stdin=slave, stdout=slave, stderr=slave, env=environment)
        os.close(slave)
        while True:
            try:
                data = os.read(master, 65536)
            except OSError:
                break
            if not data:
                break
            text = decoder.decode(data)
            if text:
                output.write(json.dumps([round(time.monotonic() - started, 6), "o", text], ensure_ascii=False) + "\n")
                output.flush()
                sys.stdout.write(text)
                sys.stdout.flush()
        code = process.wait()
finally:
    os.close(master)
raise SystemExit(code)
