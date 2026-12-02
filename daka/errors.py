# -*- coding: utf-8 -*-
"""退出码、接口鉴权失效码与统一异常类型。"""


EXIT_OK = 0


EXIT_PUNCH_FAILED = 1


EXIT_CDP_FAILED = 2


EXIT_LOGIN_TIMEOUT = 3


EXIT_GATE_BLOCKED = 4


EXIT_NETWORK = 5


EXIT_PAGE_CLOSED = 6


EXIT_SCHEDULE_INVALID = 7


AUTH_INVALID_CODES = {203, 2031, 500}   # 203/2031 是"重登"，500 是未认证时的业务异常

# 服务端认为今天已经打过了：这不是失败，重试只会反复拿到同样的答复。
ALREADY_PUNCHED_CODES = {331}


class DakaError(Exception):
    """带退出码的业务异常。"""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message
