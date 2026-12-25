"""화면 문장을 만드는 도구."""


def with_eul(word: str) -> str:
    """「두부를」「계란을」. 한글로 끝나지 않으면 「을(를)」."""
    code = ord(word[-1]) - 0xAC00 if word else -1
    if not 0 <= code <= 0xD7A3 - 0xAC00:
        return f"{word}을(를)"
    return word + ("을" if code % 28 else "를")
