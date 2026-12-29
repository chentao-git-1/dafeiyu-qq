"""Colab-only batch. JOB and REFERENCE are supplied by the trusted dispatcher."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import select
import shutil
import subprocess
import sys
import time
import traceback

ROOT = Path('/content/fish')
PY = ROOT / 'py/bin/python'
REF = ROOT / 'a.wav'
TEXT = '客厅瓶子里那束，确实插着，就在茶几上。可第二束，我翻了一圈，东西清单里没写着康乃馨。'
SINGER = '81aeb3ae772c70093c3de74dc23c92d983801ae4'
BREEZE = 'a43d19e718b322e1cb3b2aa66f6d37d7945f4b21'

# This runs inside the disposable Colab VM. It has no Tencent or Google
# credentials. Closing the pipe (including kernel exit) arms early release.
# The hard limit also applies if the inference process gets stuck.
RELEASE_HELPER = r"""
import os, select, signal, sys, time
from google.colab import runtime

if not os.environ.get('TBE_RUNTIME_ADDR') or not callable(getattr(runtime, 'unassign', None)):
    raise RuntimeError('Colab self-release unavailable')
print('armed', flush=True)
if select.select([sys.stdin], [], [], 720)[0]:
    # Let the CLI collect output and perform its normal unassign first.
    time.sleep(18)

def timed_out(*_):
    raise TimeoutError()

signal.signal(signal.SIGALRM, timed_out)
for delay in (0, 5, 15):
    time.sleep(delay)
    signal.alarm(12)
    try:
        runtime.unassign()
        break
    except Exception:
        pass
    finally:
        signal.alarm(0)
"""


def start_release_helper():
    if not os.environ.get('TBE_RUNTIME_ADDR'):
        raise RuntimeError('Missing Colab runtime management service')
    helper = subprocess.Popen(
        [sys.executable, '-u', '-c', RELEASE_HELPER],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        start_new_session=True, close_fds=True,
    )
    if not select.select([helper.stdout], [], [], 25)[0] or helper.stdout.readline() != b'armed\n':
        helper.stdin.close()
        helper.stdout.close()
        raise RuntimeError('Cannot confirm independent runtime release')
    helper.stdout.close()
    return helper


def guarded_speech(job, reference):
    if job.get('kind') != 'speech':
        raise ValueError('Expected a speech job')
    helper = start_release_helper()
    try:
        phase('guarded')
        main(job, reference)
    finally:
        helper.stdin.close()


def phase(label):
    print('FISH_STEP', label, flush=True)

def run(*args, cwd=ROOT, timeout=540):
    p = subprocess.run(list(map(str, args)), cwd=cwd, capture_output=True,
                       timeout=timeout, text=True, errors='replace')
    if p.returncode:
        # Do not put command arguments, text or signed download URLs into errors.
        for line in (p.stderr+'\n'+p.stdout).splitlines()[-25:]:
            if re.match(r'^[A-Za-z.]+Error:|^error:|^fatal:|^  [×╰]', line):
                print('FISH_DIAG', re.sub(r'https?://\S+', '[url]', line)[:180], flush=True)
        raise RuntimeError('failed step: '+Path(str(args[0])).name)

def checkout(project, rev):
    dest = ROOT/'model-code'
    run('git','clone','-q','https://github.com/'+project+'.git',dest)
    run('git','checkout','-q',rev,cwd=dest)
    return dest

def install(*packages):
    phase('dependencies')
    run('uv','pip','install','--python',PY,*packages)

def speak(job):
    dest=checkout('breezeblue-ai/breeze-tts',BREEZE)
    for rel in ('breeze_infer/runtime.py','models/breeze.py'):
        path=dest/rel
        path.write_text(path.read_text().replace('dtype=torch.bfloat16,','dtype=torch.float16,'))
    if not shutil.which('sox'):
        run('apt-get','install','-qy','sox')
    install('-r',dest/'requirements.txt','setuptools<81','torchvision==0.24.1')
    phase('weights')
    run(PY,'-c',"from huggingface_hub import snapshot_download; snapshot_download('BreezeBlue/Breeze-TTS-2',revision='3e28c5151381a722f1d8661b4118c298caa77aa4',local_dir='weights',max_workers=3)")
    phase('breeze')
    out=ROOT/'speech.wav'
    run(PY,'infer.py',ROOT/'weights','--ref-audio',REF,'--ref-text',TEXT,
        '--text='+job['text'],'--cfg-scale','1','--seed','73','--no-fast-all','--output',out,cwd=dest)
    return out

def sing(job):
    dest=checkout('Soul-AILab/SoulX-Singer',SINGER)
    install('torch==2.6.0','torchaudio==2.6.0','numpy==1.26.4','transformers==4.41.2',
            'omegaconf==2.3.0','soundfile==0.13.1','accelerate==1.11.0','librosa==0.11.0',
            'scipy==1.15.3','pypinyin==0.55.0','setuptools<81','huggingface-hub<1')
    phase('weights')
    run(PY,'-c',"from huggingface_hub import hf_hub_download; hf_hub_download('Soul-AILab/SoulX-Singer','model.pt',revision='40493ad90286056c7a9095035164434a79daa8c9',local_dir='weights')")
    phase('score')
    (ROOT/'lyrics.json').write_text(json.dumps(job,ensure_ascii=False))
    (ROOT/'score.py').write_text(SCORE_CODE)
    run(PY,ROOT/'score.py',cwd=dest)
    phase('soulx')
    run(PY,'-m','cli.inference','--model_path',ROOT/'weights/model.pt',
        '--prompt_wav_path',REF,'--prompt_metadata_path',ROOT/'reference.json',
        '--target_metadata_path',ROOT/'target.json','--control','score',
        '--save_dir',ROOT/'song',cwd=dest)
    return ROOT/'song/generated.wav'

def main(job, reference):
    import numpy as np
    import soundfile as sf
    ROOT.mkdir(exist_ok=True)
    REF.write_bytes(base64.b64decode(reference))
    os.environ.update(HF_HUB_DISABLE_XET='1',HF_HUB_DOWNLOAD_TIMEOUT='160',
                      HF_HUB_DISABLE_TELEMETRY='1',OMP_NUM_THREADS='2')
    device=subprocess.check_output(['nvidia-smi','--query-gpu=name','--format=csv,noheader'],text=True).strip()
    if 'T4' not in device:
        raise RuntimeError('Requires T4')
    phase('T4')
    if not shutil.which('uv'):
        run(sys.executable,'-m','pip','install','-q','uv')
    run('uv','venv','--python','3.12',PY.parents[1])
    path=sing(job) if job['kind']=='song' else speak(job)
    audio,rate=sf.read(path)
    if rate!=24000 or audio.ndim!=1 or not .3<len(audio)/rate<115 or not np.isfinite(audio).all() or np.max(abs(audio))<.005:
        raise ValueError('invalid audio')
    f=io.BytesIO()
    sf.write(f,audio,rate,format='WAV',subtype='PCM_16')
    raw=f.getvalue()
    blob=base64.b64encode(raw).decode()
    for i in range(0,len(blob),8192):
        print('FISH_DATA',i,blob[i:i+8192],flush=True)
        if i%131072==0:time.sleep(.16)
    print('FISH_END',len(raw),hashlib.sha256(raw).hexdigest(),flush=True)

if __name__=='__main__':
    if JOB.get('kind') == 'speech':
        guarded_speech(JOB, REFERENCE)
    else:
        main(JOB, REFERENCE)
