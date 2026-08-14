"""
tasks.py - simple persistent to-do list for Markus.

Stored at ~/.markus_tasks.json as a list of
{"text": ..., "done": bool, "category": "today" | "project"}.
assistant.py calls into this from Claude tool calls (add_task,
list_tasks, complete_task); assistant_dashboard.py's Productivity page
reads today_tasks()/project_tasks() to show what's still outstanding.

"category" is new - tasks saved before this existed won't have the key,
so every read treats a missing category as "today" (load_tasks() below
patches this in rather than requiring every caller to guard for it).
"""

import json
import os

TASKS_PATH = os.path.expanduser("~/.markus_tasks.json")
CATEGORIES = ("today", "project")


def load_tasks():
    try:
        with open(TASKS_PATH, "r") as f:
            tasks = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return []
    for t in tasks:
        t.setdefault("category", "today")
    return tasks


def save_tasks(tasks):
    with open(TASKS_PATH, "w") as f:
        json.dump(tasks, f)


def add_task(text, category="today"):
    if category not in CATEGORIES:
        category = "today"
    tasks = load_tasks()
    tasks.append({"text": text, "done": False, "category": category})
    save_tasks(tasks)
    return tasks


def complete_task(text):
    """Marks the first open task whose text contains the given fragment
    (case-insensitive) as done. Returns (tasks, matched_text_or_None)."""
    tasks = load_tasks()
    needle = text.lower()
    for t in tasks:
        if not t["done"] and needle in t["text"].lower():
            t["done"] = True
            save_tasks(tasks)
            return tasks, t["text"]
    return tasks, None


def clear_today_tasks():
    """Deletes every 'today' task (done or not) and keeps everything else.
    Used by the dashboard's Productivity page 'Clear today' button."""
    tasks = load_tasks()
    tasks = [t for t in tasks if t["category"] != "today"]
    save_tasks(tasks)
    return tasks


def open_tasks():
    return [t for t in load_tasks() if not t["done"]]


def today_tasks():
    return [t for t in open_tasks() if t["category"] == "today"]


def project_tasks():
    return [t for t in open_tasks() if t["category"] == "project"]
