"""Windows services and programs that affect the phone connection."""

import win32com.client

WPD_ENUMERATOR = "WPDBusEnum"  # Portable Device Enumerator Service
ITUNES = "iTunes.exe"


def service_state(name: str) -> str | None:
    """Return the state of a Windows service, such as "Running", or None if not installed."""
    wmi = win32com.client.GetObject("winmgmts:")
    for service in wmi.ExecQuery(f"SELECT State FROM Win32_Service WHERE Name = '{name}'"):
        return str(service.State)
    return None


def process_running(name: str) -> bool:
    """Return whether a process with this executable name, such as "iTunes.exe", is running."""
    wmi = win32com.client.GetObject("winmgmts:")
    return len(wmi.ExecQuery(f"SELECT ProcessId FROM Win32_Process WHERE Name = '{name}'")) > 0
