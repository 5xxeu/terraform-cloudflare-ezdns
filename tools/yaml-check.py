#!/usr/bin/env python3
"""Check record files in YAML for what yamldecode changes without an error.

Terraform decodes YAML 1.1 and keeps the last of two equal keys of a mapping: a name
written twice in records keeps only its last records, and an attribute written twice
(proxied: true, then proxied: false) its last value. An unquoted key that YAML 1.1
reads as another type becomes another text: the names on, yes and y become "true",
no, off and n "false", 010 "10" and 1e3 "1000", so the records land on another name.
The module gets the decoded records and cannot see either. Run this before plan:

    python3 yaml-check.py records.ezdns.yaml mail.ezdns.yaml

It reports each repeated key with the line of the first one, and each unquoted key
that YAML 1.1 reads as a boolean, a number or null (quote it: "on", "010"; a whole
number such as 10 stays the same text). Values are not checked
here: the module rejects booleans and warns about numbers in text values. Merge keys
(<<) are taken as they are. The output names keys and lines, never values.

Python 3.8 or later with PyYAML. Exit status: 0 when the files have no such keys, 1
when they have, 2 when a file cannot be read or is not YAML, or PyYAML is missing.
"""

import argparse
import re
import sys

try:
    import yaml
except ImportError:
    print("yaml-check: PyYAML is needed (pip install pyyaml)", file=sys.stderr)
    raise SystemExit(2)

# Plain scalars that YAML 1.1 reads as booleans or null (PyYAML does not take y and n
# as booleans, the decoder of Terraform does)
OTHER_TYPES = re.compile(r"y|Y|yes|Yes|YES|n|N|no|No|NO|true|True|TRUE|false|False|FALSE|"
                         r"on|On|ON|off|Off|OFF|~|null|Null|NULL|")
# A whole number in decimal without leading zeros stays the same text
SAME_NUMBER = re.compile(r"0|-?[1-9][0-9]*")
# Numbers of YAML 1.1 that the decoder of Terraform keeps as text, unlike PyYAML (0b101,
# 1:20), and words that float() reads as numbers (nan, inf, infinity)
SAME_TEXT = re.compile(r"[-+]?(0b[01_]+|[1-9][0-9_]*(:[0-5]?[0-9])+(\.[0-9_]*)?|nan|inf|infinity)", re.IGNORECASE)


def changed(key):
    """Whether yamldecode reads a plain key as another type, so its text may change."""
    text = key.value
    if OTHER_TYPES.fullmatch(text):
        return True
    if SAME_NUMBER.fullmatch(text) or SAME_TEXT.fullmatch(text):
        return False
    if key.tag != "tag:yaml.org,2002:str":
        return True
    try:
        float(text.replace("_", ""))
        return True
    except ValueError:
        pass
    try:
        int(text.replace("_", ""), 0)
        return True
    except ValueError:
        return text in (".inf", ".Inf", ".INF", "+.inf", "-.inf", ".nan", ".NaN", ".NAN")


def problems(node, path, where):
    found = []
    stack = [(node, path)]
    seen = set()
    while stack:
        node, path = stack.pop()
        # An alias is the node it refers to: check it once
        if id(node) in seen:
            continue
        seen.add(id(node))
        if isinstance(node, yaml.SequenceNode):
            stack += [(item, f"{path}[{i}]") for i, item in enumerate(node.value)]
            continue
        if not isinstance(node, yaml.MappingNode):
            continue
        first = {}
        for key, value in node.value:
            line = key.start_mark.line + 1
            if key.tag == "tag:yaml.org,2002:merge":
                stack.append((value, path))
                continue
            if not isinstance(key, yaml.ScalarNode):
                found.append((line, f"a key in {path or 'the document'} is not a name"))
                continue
            name = f"{path}.{key.value}" if path else key.value
            if key.style is None and changed(key):
                found.append((line, f'the key {name} is read as a boolean, a number or null, not as text, and may become another text (on: "true", 010: "10"): quote it'))
            if key.value in first:
                found.append((line, f"the key {name} is repeated (first at line {first[key.value]}): only the last one counts"))
            else:
                first[key.value] = line
            stack.append((value, name))
    return [f"{where}:{line}: {text}" for line, text in sorted(found)]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("files", nargs="+", help="YAML files with records")
    args = parser.parse_args(argv)
    found = []
    for path in args.files:
        try:
            with open(path, encoding="utf-8") as f:
                root = yaml.compose(f, Loader=yaml.SafeLoader)
        except OSError as error:
            print(f"yaml-check: {path}: {error.strerror}", file=sys.stderr)
            return 2
        except yaml.YAMLError as error:
            mark = getattr(error, "problem_mark", None)
            print(f"yaml-check: {path}:{mark.line + 1 if mark else '?'}: not valid YAML", file=sys.stderr)
            return 2
        if root is not None:
            found += problems(root, "", path)
    for problem in found:
        print(problem)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
