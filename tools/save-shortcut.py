#!/usr/bin/env python3
"""Build the "Save to Library" iPhone shortcut: share a post or a page, read it in the reader.

    python3 tools/save-shortcut.py            build, sign, copy to iCloud Drive › Lifelog Shortcuts
    python3 tools/save-shortcut.py --no-sign  only write the unsigned file, to look at

On the phone: Files › iCloud Drive › Lifelog Shortcuts › Save to Library › Add Shortcut. Then in the
reader, Articles › ? › Connect the shortcut, which hands it the sync key through the share sheet.

What it does with a shared link:
    1. saves it as Shortcuts/library/<stamp>.txt in iCloud — agent.py on the Mac forwards that
    2. if it has the key, also puts it in the private repo itself, so the Mac may be asleep
Both arrive under the same name, so nothing is doubled. Text that starts with "library-key:" is the
key, kept in Shortcuts/library/key.txt.

Action formats are from the Cherri compiler's source (github.com/electrikmilk/cherri) and from
lifelog's scripts/phone-shortcuts.py, whose Save File and Get Contents of URL run on his phone.
"""
import json, os, plistlib, re, shutil, subprocess, sys, uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, ".tmp", "shortcut")
ICLOUD = os.path.expanduser("~/Library/Mobile Documents/com~apple~CloudDocs/Lifelog Shortcuts")
NAME = "Save to Library"
OBJ = "\ufffc"      # where a variable sits inside a text
n = iter(range(10**6))
new_id = lambda: str(uuid.uuid5(uuid.NAMESPACE_URL, f"markdown-kindle/save-to-library/{next(n)}")).upper()
SHARED = {"Type": "ExtensionInput"}
SHARED_URL = {"Type": "ExtensionInput", "Aggrandizements": [{"Type": "WFCoercionVariableAggrandizement", "CoercionItemClass": "WFURLContentItem"}]}


def action(kind, **p):
    p.setdefault("UUID", new_id())
    return {"WFWorkflowActionIdentifier": "is.workflow.actions." + kind, "WFWorkflowActionParameters": p}


def out(a, name):
    return {"OutputUUID": a["WFWorkflowActionParameters"]["UUID"], "OutputName": name, "Type": "ActionOutput"}


def text(template, *variables):
    spots, at = {}, 0
    for v in variables:
        at = template.index(OBJ, at)
        spots[f"{{{at}, 1}}"] = v
        at += 1
    return {"Value": {"string": template, **({"attachmentsByRange": spots} if spots else {})}, "WFSerializationType": "WFTextTokenString"}


attached = lambda v: {"Value": v, "WFSerializationType": "WFTextTokenAttachment"}
fields = lambda d: {"Value": {"WFDictionaryFieldValueItems": [{"WFItemType": 0, "WFKey": text(k), "WFValue": v} for k, v in d.items()]},
                    "WFSerializationType": "WFDictionaryFieldValue"}


def if_contains(variable, needle, then, otherwise=()):
    g = new_id()
    start = action("conditional", GroupingIdentifier=g, WFControlFlowMode=0, WFCondition=99, WFConditionalActionString=needle,
                   WFInput={"Type": "Variable", "Variable": attached(variable)})
    del start["WFWorkflowActionParameters"]["UUID"]
    mid = [action("conditional", GroupingIdentifier=g, WFControlFlowMode=1), *otherwise] if otherwise else []
    return [start, *then, *mid, action("conditional", GroupingIdentifier=g, WFControlFlowMode=2)]


def save(what, path):
    return action("documentpicker.save", WFInput=attached(what), WFFileDestinationPath=path, WFSaveFileOverwrite=True, WFAskWhereToSave=False)


def say(title, body):
    return action("notification", WFNotificationActionTitle=text(title), WFNotificationActionBody=text(body), WFNotificationActionSound=False)


def build(repo):
    raw = action("gettext", WFTextActionText=text(OBJ, SHARED))
    # -- the key, handed over by the reader
    bare = action("text.replace", WFInput=text(OBJ, out(raw, "Text")), WFReplaceTextFind="library-key:", WFReplaceTextReplace="",
                  WFReplaceTextCaseSensitive=False, WFReplaceTextRegularExpression=False)
    keep = action("gettext", WFTextActionText=text(OBJ, out(bare, "Updated Text")))
    connect = [bare, keep, save(out(keep, "Text"), text("library/key.txt")), say("Library connected", "Share any post or page to Save to Library.")]
    # -- a link (or, without one, the text itself)
    link = action("gettext", WFTextActionText=text(OBJ, SHARED_URL))
    var = {"Type": "Variable", "VariableName": "payload"}
    pick = if_contains(out(link, "Text"), "http",
                       [action("setvariable", WFVariableName="payload", WFInput=attached(out(link, "Text")))],
                       [action("setvariable", WFVariableName="payload", WFInput=attached(out(raw, "Text")))])
    payload = action("gettext", WFTextActionText=text(OBJ, var))
    stamp = action("format.date", WFDate=text(OBJ, {"Type": "CurrentDate"}), WFDateFormatStyle="Custom", WFDateFormat="yyyyMMdd-HHmmss", WFTimeFormatStyle="None")
    when = out(stamp, "Formatted Date")
    key = action("documentpicker.open", WFGetFilePath=text("library/key.txt"), WFFileErrorIfNotFound=False, WFShowFilePicker=False)
    key_text = action("gettext", WFTextActionText=text(OBJ, out(key, "File")))
    key_trim = action("text.trimwhitespace", WFInput=text(OBJ, out(key_text, "Text")))
    b64 = action("base64encode", WFInput=attached(out(payload, "Text")), WFEncodeMode="Encode", WFBase64LineBreakMode="None")
    put = action("downloadurl", WFURL=text(f"https://api.github.com/repos/{repo}/contents/articles/in-{OBJ}.txt", when), WFHTTPMethod="PUT", ShowHeaders=True,
                 WFHTTPHeaders=fields({"Authorization": text("Bearer " + OBJ, out(key_trim, "Text")), "Accept": text("application/vnd.github+json")}),
                 WFHTTPBodyType="JSON", WFJSONValues=fields({"message": text("article"), "content": text(OBJ, out(b64, "Base64 Encoded"))}))
    send = [link, *pick, payload, stamp, save(out(payload, "Text"), text(f"library/{OBJ}.txt", when)), key, key_text, key_trim,
            *if_contains(out(key_trim, "Text"), "_", [b64, put]), say("Saved to your Library", "It is there the next time you open it.")]
    return {"WFWorkflowClientVersion": "2607.0.2", "WFWorkflowMinimumClientVersion": 900, "WFWorkflowMinimumClientVersionString": "900",
            "WFWorkflowIcon": {"WFWorkflowIconStartColor": 4271458815, "WFWorkflowIconGlyphNumber": 59511}, "WFWorkflowImportQuestions": [],
            "WFWorkflowTypes": ["ActionExtension"], "WFWorkflowHasShortcutInputVariables": True,
            "WFWorkflowInputContentItemClasses": ["WFURLContentItem", "WFSafariWebPageContentItem", "WFStringContentItem"],
            "WFWorkflowActions": [raw, *if_contains(out(raw, "Text"), "library-key:", connect, send)]}


def verify(data):
    """Every reference must point at an earlier action, every block must close: on the phone a broken one is a tap that does nothing."""
    seen, groups = set(), {}
    for i, a in enumerate(data["WFWorkflowActions"]):
        p = a["WFWorkflowActionParameters"]
        for ref in re.findall(r'"OutputUUID": "([^"]+)"', json.dumps(p)):
            if ref not in seen:
                sys.exit(f"action {i} ({a['WFWorkflowActionIdentifier']}) uses something not made yet")
        seen.add(p.get("UUID"))
        if "GroupingIdentifier" in p:
            groups.setdefault(p["GroupingIdentifier"], []).append(p["WFControlFlowMode"])
    if any(m not in ([0, 2], [0, 1, 2]) for m in groups.values()):
        sys.exit("a condition is not closed properly")
    return data


def main():
    try:
        with open(os.path.join(ROOT, "tools", "narrate", "agent.json"), encoding="utf-8") as fh:
            repo = json.load(fh)["repo"]
    except (OSError, KeyError, ValueError):
        sys.exit("Which private repo? Run tools/narrate/agent.py --setup first.")
    os.makedirs(OUT, exist_ok=True)
    plain, signed = os.path.join(OUT, NAME + ".unsigned.shortcut"), os.path.join(OUT, NAME + ".shortcut")
    with open(plain, "wb") as fh:
        plistlib.dump(verify(build(repo)), fh, fmt=plistlib.FMT_BINARY)
    if "--no-sign" in sys.argv:
        print(plain)
        return
    r = subprocess.run(["shortcuts", "sign", "--mode", "anyone", "--input", plain, "--output", signed], capture_output=True, text=True)
    if r.returncode or not os.path.exists(signed):
        sys.exit("signing failed: " + (r.stderr or r.stdout).strip()[-300:])
    os.makedirs(ICLOUD, exist_ok=True)
    shutil.copy(signed, ICLOUD)
    print(f"Files › iCloud Drive › {os.path.basename(ICLOUD)} › {NAME}: tap it on the iPhone, then Add Shortcut")


if __name__ == "__main__":
    main()
