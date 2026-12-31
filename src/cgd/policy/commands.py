"""Which shell commands only look, and which have an effect that cannot be taken back."""

import re
import shlex

# None of them writes, starts other programs or uses the internet, whatever the arguments are.
LOOKS = frozenset(
    {
        "ls", "cat", "head", "tail", "wc", "grep", "cut", "stat", "du", "df", "pwd", "echo",
        "basename", "dirname", "realpath", "whoami", "id", "uname", "free", "uptime",
        "md5sum", "sha256sum",
    }
)  # fmt: skip
# Outside of quotation marks, these can start something else or write into a file.
SHELL = re.compile(r"[;&<>$`(){}\n\\]")
FINAL = re.compile(
    r"""
    (?:^|[\s;&|(`'"/]) (?:
        rm | rmdir | unlink | shred | dd | mkfs[.\w]* | truncate | wipefs | sudo | su | pkexec
        | doas | kill | killall | pkill | shutdown | reboot | poweroff | eval | curl | wget | ssh
        | scp | sftp | rsync | nc | ncat | telnet | ftp | sendmail | mail
        | git \s+ (?:-\S+\s+)* (?:push|reset|clean|checkout|restore|rebase|filter-branch|gc)
    ) (?=$|[\s;&|)'"])
    | \s-delete\b | \brmtree\b | \b(?:os|path)\.(?:remove|unlink)\b
    """,
    re.VERBOSE,
)


# The same in a text that is probably none: only at the beginning of a line.
FINAL_LINE = re.compile(
    r"^\s*(?:sudo|rm|rmdir|shred|dd|mkfs\S*|truncate|pkexec|killall|pkill|curl|wget|ssh|scp|rsync"
    r"|git (?:push|reset|clean))\s+\S",
    re.MULTILINE,
)


def only_looks(command: str) -> bool:
    """Whether a command runs without asking. Whatever is not obviously harmless does not."""
    if SHELL.search(command.strip()):
        return False
    try:
        parts = [shlex.split(part) for part in command.split("|")]
    except ValueError:  # a quotation mark is not closed
        return False
    return all(part and part[0] in LOOKS for part in parts)


def is_final(command: str) -> bool:
    """Deletes, sends or needs special rights, so approval for a task does not cover it.

    This finds the usual cases. A program can hide what it does.
    """
    return bool(FINAL.search(command))


# What passes data on, even to a place that is known.
UPLOADS = re.compile(
    r"""
    \bcurl\b[^|;&\n]*\s(?:-d|--data\S*|-F|--form\S*|-T|--upload-file|--json
        |(?:-X|--request)[\s=]*(?:POST|PUT|PATCH|DELETE))(?=[\s=@]|$)
    | \bwget\b[^|;&\n]*\s--(?:post|method|body)\S*
    | \b(?:twine|npm|yarn|pnpm|cargo|poetry|uv)\s+(?:\S+\s+)?(?:upload|publish)\b
    | \b(?:docker|podman)\s+push\b
    | [|]\s*(?:sudo\s+)?(?:/\S*/)?(?:ba|z|da)?sh\b | [|]\s*python\S*\b
    """,
    re.VERBOSE | re.IGNORECASE,
)
DOWNLOADS = re.compile(r"\b(?:curl|wget)\b")
HOST = re.compile(r"\b(?:https?|wss?|ftp|git|ssh)://(?:[^\s/@'\"]+@)?([\w.-]+)", re.IGNORECASE)
# Where packages come from.
USUAL_HOSTS = frozenset(
    {
        "pypi.org", "files.pythonhosted.org", "registry.npmjs.org", "registry.yarnpkg.com",
        "crates.io", "index.crates.io", "static.crates.io", "proxy.golang.org", "sum.golang.org",
        "rubygems.org", "repo.maven.apache.org", "github.com", "codeload.github.com",
        "raw.githubusercontent.com", "objects.githubusercontent.com",
    }
)  # fmt: skip


def hosts_in(command: str) -> list[str]:
    return [host.lower().rstrip(".") for host in HOST.findall(command)]


def needs_a_look(command: str) -> bool:
    """Whether a command asks even in a project that the user has opened: it deletes, passes
    something on, needs special rights, or runs what it has just loaded."""
    return is_final(DOWNLOADS.sub(" ", command)) or bool(UPLOADS.search(command))


def looks_final(text: str) -> bool:
    """Whether a text would be such a command if a terminal happened to be active."""
    return bool(FINAL_LINE.search(text))
