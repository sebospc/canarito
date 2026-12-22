#!/usr/bin/env python3
"""Builds Canarito/Localizable.xcstrings (es source, en translation) and InfoPlist.xcstrings.

Keys come from the compiler: build once, then run `python3 tools/strings.py <derived-data>`. With no
argument the keys are those of translations_en.py: a PC with no Xcode can add strings, and the next run
with derived data checks them against the code (a key the code no longer uses shows as UNUSED there).
English lives in tools/translations_en.py, with the alert keys of a shared server (PUSH_KEYS) and the UNGRD guide's words
(GUIDE_EN), which the app looks up by the quote. A key without English fails the run: a screen in
Spanish on an English phone is a bug, and the alert text is the one place it must never happen.
"""
import json, pathlib, sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from translations_en import EN, GUIDE_EN, INFO_PLIST, PUSH_KEYS  # noqa: E402


def extracted_keys(derived_data):
    keys = set()
    for path in pathlib.Path(derived_data).rglob("*.stringsdata"):
        if "arm64" not in path.parts:
            continue
        data = json.loads(path.read_text())
        if "/ios/Canarito/" not in data.get("source", ""):
            continue
        for entries in data.get("tables", {}).get("Localizable", []):
            if entries["key"]:
                keys.add(entries["key"])
    return keys


def entry(es, en):
    return {"extractionState": "manual", "localizations": {
        "es": {"stringUnit": {"state": "translated", "value": es}},
        "en": {"stringUnit": {"state": "translated", "value": en}}}}


def catalog(source, translations):
    """App strings, whose key is the Spanish, plus the push keys and the guide's words, which are not in the code."""
    pairs = {key: (key, translations[key]) for key in source} | PUSH_KEYS | {quote: (quote, en) for quote, en in GUIDE_EN.items()}
    strings = {key: entry(*pairs[key]) for key in sorted(pairs)}
    return {"sourceLanguage": "es", "strings": strings, "version": "1.0"}


def info_catalog():
    """Permission prompts: the key is the Info.plist property, Spanish is the base value."""
    strings = {key: entry(es, en) for key, (es, en) in INFO_PLIST.items()}
    return {"sourceLanguage": "es", "strings": strings, "version": "1.0"}


def main():
    app = HERE.parent / "Canarito"
    keys = extracted_keys(sys.argv[1]) if len(sys.argv) > 1 else set(EN)
    missing = sorted(keys - EN.keys())
    unused = sorted(EN.keys() - keys)
    if missing:
        print("MISSING English for:", *missing, sep="\n  ")
    if unused:
        print("UNUSED translations:", *unused, sep="\n  ")
    if missing:
        sys.exit(1)
    (app / "Localizable.xcstrings").write_text(json.dumps(catalog(keys, EN), ensure_ascii=False, indent=2) + "\n")
    (app / "InfoPlist.xcstrings").write_text(json.dumps(info_catalog(), ensure_ascii=False, indent=2) + "\n")
    print(f"{len(keys)} strings, {len(PUSH_KEYS)} push keys")


if __name__ == "__main__":
    main()
