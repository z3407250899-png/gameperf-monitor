"""PyInstaller 打包入口（打包成单文件 exe 时从这里启动）。"""

import sys

from gameperf.cli import main

if __name__ == "__main__":
    sys.exit(main())
