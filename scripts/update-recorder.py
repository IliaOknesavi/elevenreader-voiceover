#!/usr/bin/env python3
"""Prepare the unpacked extension, then invoke its authorised native UI update."""
from pathlib import Path
import argparse,subprocess,sys

p=argparse.ArgumentParser()
p.add_argument('--prepare-only',action='store_true',help='Copy sources without operating the settings window')
a=p.parse_args();folder=Path(__file__).resolve().parent
subprocess.run([sys.executable,str(folder/'reader.py'),'setup'],check=True)
if not a.prepare_only:
 result=subprocess.run(['osascript',str(folder/'reload-recorder.applescript')],capture_output=True,text=True)
 print((result.stdout or result.stderr).strip())
 sys.exit(result.returncode)
