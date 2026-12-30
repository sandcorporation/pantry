"""화면 문장을 만드는 도구."""


def with_eul(word: str) -> str:
    """「두부를」「계란을」. 한글로 끝나지 않으면 「을(를)」."""
    return _josa(word, "을", "를")


def with_eun(word: str) -> str:
    """「두부는」「계란은」."""
    return _josa(word, "은", "는")


def with_i(word: str) -> str:
    """「두부가」「계란이」."""
    return _josa(word, "이", "가")


def with_ro(word: str) -> str:
    """「1모로」「양 안 적음으로」「200g으로」「2L로」. ㄹ 받침은 「로」."""
    code = ord(word[-1]) - 0xAC00 if word else -1
    if 0 <= code <= 0xD7A3 - 0xAC00:
        return word + ("로" if code % 28 in (0, 8) else "으로")
    return word + ("으로" if word[-1:] == "g" else "로")


def _josa(word: str, closed: str, opened: str) -> str:
    code = ord(word[-1]) - 0xAC00 if word else -1
    if not 0 <= code <= 0xD7A3 - 0xAC00:
        return f"{word}{closed}({opened})"
    return word + (closed if code % 28 else opened)
