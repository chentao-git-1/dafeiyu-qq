"""Export a private CSV of confirmed conversations for human review."""
import argparse
import json
from pathlib import Path
import random
import sqlite3
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
from dafeiyu.memory.state import OWNER, FAMILY
from dafeiyu.runtime.human_review import export_sample


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data',type=Path,required=True,help='AstrBot data directory containing plugin_data')
    parser.add_argument('--count',type=int,default=50)
    parser.add_argument('--identities',type=Path,help='同安装脚本所用的本地身份映射 JSON')
    parser.add_argument('--out-dir',type=Path,default=Path.home()/'dafeiyu-private-reviews')
    args=parser.parse_args()
    directory=args.out_dir.expanduser().resolve()
    if directory==ROOT or ROOT in directory.parents:
        parser.error('请使用仓库外的私有输出目录')
    path=None
    try:
        identities=json.loads(args.identities.read_text()) if args.identities else {}
        if not isinstance(identities,dict):raise ValueError('身份映射须为 JSON 对象')
        owner=str(identities.get(OWNER,OWNER))
        known={str(identities.get(k,k)) for k in FAMILY if k!=OWNER}
        directory.mkdir(mode=0o700,parents=True,exist_ok=True)
        with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8-sig',newline='',prefix='听澜评测-',
                suffix='.csv',dir=directory,delete=False) as out:
            path=Path(out.name)
            size=export_sample(args.data,out,args.count,owner,known,random.SystemRandom())
    except (ValueError,OSError,sqlite3.Error) as error:
        if path:path.unlink(missing_ok=True)
        parser.exit(1,f'无法生成评测表。{error}\n')
    print(f'已导出 {size} 轮到 {path}')


if __name__=='__main__':
    main()
