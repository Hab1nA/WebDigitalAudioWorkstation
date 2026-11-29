"""List (default) or delete the files macOS leaves when it copies onto another system: "._name" sidecars (Finder
metadata, AppleDouble) and .DS_Store. A "._" file is only taken when it starts with AppleDouble's signature, so a real
file that happens to be named "._something" stays. Any characters in the names are fine (spaces, Japanese …).

    python3 clean_mac_sidecars.py FOLDER            # list what would go
    python3 clean_mac_sidecars.py FOLDER --delete   # delete it

Needs nothing but Python 3.
"""

import os
import sys

APPLEDOUBLE = b"\x00\x05\x16\x07"


def sidecars(root):
    for folder, dirs, files in os.walk(root):
        for name in files:
            p = os.path.join(folder, name)
            if name == ".DS_Store":
                yield p
            elif name.startswith("._"):
                try:
                    with open(p, "rb") as f:
                        if f.read(4) == APPLEDOUBLE:
                            yield p
                except OSError:
                    pass


def main():
    args = [a for a in sys.argv[1:] if a != "--delete"]
    delete = "--delete" in sys.argv[1:]
    if len(args) != 1 or not os.path.isdir(args[0]):
        sys.exit(__doc__)
    found = list(sidecars(args[0]))
    for p in found:
        print(repr(p) if any(c in p for c in "\n\r\t") else p)
        if delete:
            os.remove(p)
    print(f"\n{'删除了' if delete else '找到'} {len(found)} 个" + ("" if delete or not found else "（加 --delete 删除）"))


if __name__ == "__main__":
    main()
