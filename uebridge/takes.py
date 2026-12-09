"""Take list conventions (pure Python): `== Group ==` header takes, `[X]` skipped takes, `<name>_1P` first-person takes."""
import re
from dataclasses import dataclass
from typing import List, Optional

_SKIP_RE = re.compile(r"\[X\]\s*$")


@dataclass
class TakeInfo:
    name: str
    is_header: bool = False
    group: str = ""          # full take name of the header above, "" before the first header
    group_label: str = ""    # the header without '=' and surrounding spaces ("Attacks 1P")
    skip: bool = False
    kind: str = "3P"         # "1P" when the name ends with the pair suffix
    pair_name: Optional[str] = None  # 1P take: the 3P take's name


def header_label(name: str) -> str:
    return name.strip().strip("=").strip()


def is_header(name: str) -> bool:
    return name.strip().startswith("==")


def parse_takes(names, pair_suffix: str = "_1P") -> List[TakeInfo]:
    out = []
    group, label = "", ""
    for n in names:
        if is_header(n):
            group, label = n, header_label(n)
            out.append(TakeInfo(name=n, is_header=True, group=n, group_label=label))
            continue
        ti = TakeInfo(name=n, group=group, group_label=label, skip=bool(_SKIP_RE.search(n)))
        if pair_suffix and n.endswith(pair_suffix) and len(n) > len(pair_suffix):
            ti.kind = "1P"
            ti.pair_name = n[:-len(pair_suffix)]
        out.append(ti)
    return out


def mirror_group_label(label: str) -> Optional[str]:
    """'Attacks 1P' -> 'Attacks' (the 3P group whose settings a 1P group falls back to); None when it is not a 1P label."""
    s = label.strip()
    if s.endswith(" 1P") and len(s) > 3:
        return s[:-3].rstrip()
    return None
