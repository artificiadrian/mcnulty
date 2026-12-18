"""The security tools the image installs, declared once so the system prompt can name them and the image
test can prove each one is there. The list is a fact about the image built from `Dockerfile`; outside that
image the tools may be missing. Later Python wrappers for these tools build on this list."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Program:
    command: str
    """The executable, which the image test looks up on PATH."""
    summary: str
    """One line for the system prompt."""


SECURITY_TOOLS = (
    Program("nmap", "scan hosts and ports"),
    Program("sqlmap", "find and exploit SQL injection"),
    Program("ffuf", "fuzz web paths and parameters"),
    Program("whatweb", "fingerprint web technologies"),
    Program("curl", "make HTTP requests"),
    Program("git", "clone and read repositories"),
)

WORDLISTS = "/usr/share/seclists/Discovery/Web-Content"
"""ffuf wordlists the image fetches from SecLists."""


def catalog():
    """The tools line for the system prompt."""
    tools = ", ".join(f"{program.command} ({program.summary})" for program in SECURITY_TOOLS)
    return f"The machine has these security tools: {tools}, and ffuf wordlists in {WORDLISTS}."
