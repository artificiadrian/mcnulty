"""The tools and Python packages the image installs, declared once so the system prompt can name them and
the image test can prove each one is there. The lists are facts about the image built from `Dockerfile`;
outside that image they may be missing."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Program:
    command: str
    """The executable."""
    summary: str
    """One line for the system prompt."""
    probe: str
    """A command line that exits zero when the tool runs, for the image test."""


TOOLS = (
    Program("nmap", "scan hosts and ports", "nmap --version"),
    Program("sqlmap", "find and exploit SQL injection", "sqlmap --version"),
    Program("ffuf", "fuzz web paths and parameters", "ffuf -V"),
    Program("whatweb", "fingerprint web technologies", "whatweb --version"),
    Program("curl", "make HTTP requests", "curl --version"),
    Program("git", "clone and read repositories", "git --version"),
    Program("ip", "list interfaces and routes", "ip -V"),
    Program("ss", "list sockets", "ss -V"),
    Program("node", "run JavaScript", "node --version"),
)

PACKAGES = ("requests", "httpx", "websockets", "websocket", "boto3", "playwright")
"""Import names of the packages in the machine's Python. `websocket` is the websocket-client package."""

WORDLISTS = "/usr/share/seclists/Discovery/Web-Content"
"""ffuf wordlists the image fetches from SecLists."""
WORDLIST_FILES = (
    "common.txt",
    "raft-small-directories.txt",
    "raft-small-files.txt",
    "raft-small-words.txt",
    "raft-medium-directories.txt",
    "raft-medium-files.txt",
    "raft-medium-words.txt",
)
"""The lists the Dockerfile fetches into WORDLISTS, for the image test."""


def catalog():
    """The tools line for the system prompt."""
    tools = ", ".join(f"{program.command} ({program.summary})" for program in TOOLS)
    packages = ", ".join(PACKAGES)
    return (
        f"The machine has these tools: {tools}, ffuf wordlists in {WORDLISTS}, "
        f"and these Python packages: {packages}. Playwright has Firefox."
    )
