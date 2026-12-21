"""The tools and Python packages the image installs, declared once so the system prompt can name them and
the image test can prove each one is there. The lists are facts about the image built from `Dockerfile`;
outside that image they may be missing."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Program:
    command: str
    """The executable, which the image test looks up on PATH."""
    summary: str
    """One line for the system prompt."""


TOOLS = (
    Program("nmap", "scan hosts and ports"),
    Program("sqlmap", "find and exploit SQL injection"),
    Program("ffuf", "fuzz web paths and parameters"),
    Program("whatweb", "fingerprint web technologies"),
    Program("curl", "make HTTP requests"),
    Program("git", "clone and read repositories"),
    Program("ip", "list interfaces and routes"),
    Program("ss", "list sockets"),
    Program("node", "run JavaScript"),
)

PACKAGES = ("requests", "httpx", "websockets", "websocket", "boto3", "playwright")
"""Import names of the packages in the machine's Python. `websocket` is the websocket-client package."""

WORDLISTS = "/usr/share/seclists/Discovery/Web-Content"
"""ffuf wordlists the image fetches from SecLists."""


def catalog():
    """The tools line for the system prompt."""
    tools = ", ".join(f"{program.command} ({program.summary})" for program in TOOLS)
    packages = ", ".join(PACKAGES)
    return (
        f"The machine has these tools: {tools}, ffuf wordlists in {WORDLISTS}, "
        f"and these Python packages: {packages}. Playwright has Firefox."
    )
