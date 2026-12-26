"""Which app this plugin works in: Claude Code, unless there is an app.json beside this file. Rehearse's plugins for other apps have one."""
import json
import os

APP = {"name": "claude-code", "app": "Claude Code", "ai": "Claude", "do": "/rehearse:{}",
       "settings": "in Claude Code: type /plugin, choose rehearse on the Installed tab, then Configure options"}

_other = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.json")
if os.path.exists(_other):
    with open(_other, "rb") as _f:
        APP = json.loads(_f.read().decode("utf-8"))


def do(what):
    """What the person types for a command of the plugin: task, review and so on."""
    return APP["do"].format(what)


APP.setdefault("settings", "in the settings on the review page")
