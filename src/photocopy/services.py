"""Windows services the phone connection depends on."""

import win32com.client

WPD_ENUMERATOR = "WPDBusEnum"  # Portable Device Enumerator Service


def service_state(name: str) -> str | None:
    """Return the state of a Windows service, such as "Running", or None if not installed."""
    wmi = win32com.client.GetObject("winmgmts:")
    for service in wmi.ExecQuery(f"SELECT State FROM Win32_Service WHERE Name = '{name}'"):
        return str(service.State)
    return None
