"""The tools and Python packages the image installs, declared once so the system prompt can name them and
the image test can prove each one is there. The lists are facts about the image built from `Dockerfile`;
outside that image they may be missing."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Program:
    command: str
    """The executable."""
    probe: str
    """A command line that exits zero when the tool runs, for the image test."""


TOOLS = (
    Program("nmap", "nmap --version"),
    Program("sqlmap", "sqlmap --version"),
    Program("ffuf", "ffuf -V"),
    Program("whatweb", "whatweb --version"),
    Program("curl", "curl --version"),
    Program("git", "git --version"),
    Program("ip", "ip -V"),
    Program("ss", "ss -V"),
    Program("node", "node --version"),
)

PACKAGES = ("requests", "httpx", "websockets", "websocket", "boto3", "playwright")
"""Import names of the packages in the machine's Python. `websocket` is the websocket-client package."""

WORDLISTS = "/usr/share/seclists/Discovery/Web-Content"
"""ffuf wordlists the image fetches from SecLists."""


def catalog():
    """The tools line for the system prompt."""
    tools = ", ".join(program.command for program in TOOLS)
    packages = ", ".join(PACKAGES)
    return (
        f"The machine has these tools: {tools}, ffuf wordlists in {WORDLISTS}, "
        f"and these Python packages: {packages}. Playwright has Firefox."
    )
