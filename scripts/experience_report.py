"""Print local, content-free QQ experience metrics for Beijing calendar days."""
import argparse
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from dafeiyu.runtime.experience import report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data',type=Path,required=True,help='AstrBot data directory containing plugin_data')
    parser.add_argument('--days',type=int,default=7)
    args=parser.parse_args()
    try:
        data=report(args.data,args.days)
    except (ValueError,sqlite3.Error) as error:
        parser.exit(1,f'无法读取体验数据，请检查数据目录和统计是否已开始。{error}\n')
    print(json.dumps(data,ensure_ascii=False,indent=2))


if __name__=='__main__':
    main()
