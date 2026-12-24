"""Copy adapters/_vendor/svlite.py into every adapter file that carries the block.

    python adapters/sync_vendor.py          # rewrite the copies
    python adapters/sync_vendor.py --check  # exit 1 if any copy is out of date

Each adapter is one file you can drop into its framework, so it carries its own
copy of the verify/cache code. This keeps those copies identical, and stamps
SV_VERSION from signalview.VERSION.
"""
import pathlib
import re
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
START, END = "# >>> signalview-lite", "# <<< signalview-lite <<<"
FILES = [
    "freqtrade/SignalviewStrategy.py",
    "jesse/Signalview/__init__.py",
    "hummingbot/signalview_v1.py",
    "senpi/signalview/main/scanners/scan.py",
    "webhook/relay.py",
]


def canonical():
    sys.path.insert(0, str(ROOT))
    import signalview

    src = (HERE / "_vendor" / "svlite.py").read_text()
    return re.sub(r'SV_VERSION = "[^"]*"', f'SV_VERSION = "{signalview.VERSION}"', src).strip() + "\n"


def splice(text, block):
    a = text.index(START)
    b = text.index(END) + len(END) + 1
    return text[:a] + block + text[b:]


def main(check=False):
    block, stale = canonical(), []
    targets = [HERE / "_vendor" / "svlite.py"] + [HERE / f for f in FILES]
    for path in targets:
        old = path.read_text()
        new = block if path.name == "svlite.py" else splice(old, block)
        if new != old:
            stale.append(str(path.relative_to(ROOT)))
            if not check:
                path.write_text(new)
    if stale:
        print(("out of date: " if check else "updated: ") + ", ".join(stale))
    return 1 if (check and stale) else 0


if __name__ == "__main__":
    sys.exit(main("--check" in sys.argv))
