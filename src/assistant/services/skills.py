from importlib.resources import files

NAMES = {"research", "coding", "sites", "dreaming", "commits", "secrets", "updates"}


def skill(name: str) -> str:
    if name not in NAMES:
        return "Skills: " + ", ".join(sorted(NAMES))
    return files("assistant.services").joinpath("skills", name + ".txt").read_text()[:1500]
