"""The tools and Python packages the image installs, declared once so the system prompt can name them and
the image test can prove each one is there. The lists are facts about the image built from `Dockerfile`;
outside that image they may be missing."""

COMMANDS = ("nmap", "sqlmap", "ffuf", "whatweb", "curl", "git", "ip", "ss", "node", "strings", "file", "nc")

PACKAGES = (
    "requests", "httpx", "websockets", "websocket", "boto3", "bs4", "cryptography", "jwt", "playwright",
)  # fmt: skip
"""Import names of the packages in the machine's Python. `websocket` is the websocket-client package,
`bs4` is beautifulsoup4 and `jwt` is PyJWT."""

WORDLISTS = "/usr/share/seclists/Discovery/Web-Content"
"""ffuf wordlists the image fetches from SecLists."""


def catalog():
    """The tools line for the system prompt."""
    tools = ", ".join(COMMANDS)
    packages = ", ".join(PACKAGES)
    return (
        f"The machine has these tools: {tools}, ffuf wordlists in {WORDLISTS}, "
        f"and these Python packages: {packages}. Playwright has Firefox and Chromium."
    )
