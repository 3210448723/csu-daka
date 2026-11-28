# -*- coding: utf-8 -*-
"""csu-daka 兼容启动器。

真正实现在 ``daka`` 包里，这里只是让 ``python csu_daka.py [参数]`` 这种
老用法继续可用。

用法：
    python csu_daka.py --check
    python csu_daka.py --now
    python csu_daka.py --loop
"""

import os
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from daka.cli import main  # noqa: E402  （必须先插 sys.path）


if __name__ == "__main__":
    sys.exit(main())
