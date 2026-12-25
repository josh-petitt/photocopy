"""Access to files on a USB-connected iPhone."""

from dataclasses import dataclass

from pymobiledevice3.exceptions import AfcFileNotFoundError
from pymobiledevice3.lockdown import create_using_usbmux
from pymobiledevice3.services.afc import AfcService

PHOTOS_DIR = "/DCIM"


@dataclass(frozen=True)
class PhoneStatus:
    """Identity and storage details of the connected iPhone."""

    name: str
    model: str
    ios_version: str
    udid: str
    total_bytes: int
    free_bytes: int
    photo_folders: int


async def list_dir(path: str) -> list[str]:
    """Return the sorted entry names of a directory on the connected iPhone."""
    async with await create_using_usbmux() as lockdown, AfcService(lockdown) as afc:
        return sorted(await afc.listdir(path))


async def check_phone() -> PhoneStatus:
    """Connect to the iPhone and return its status."""
    async with await create_using_usbmux() as lockdown, AfcService(lockdown) as afc:
        info = await afc.get_device_info()
        try:
            photo_folders = len(await afc.listdir(PHOTOS_DIR))
        except AfcFileNotFoundError:
            photo_folders = 0
        values = lockdown.short_info
        product_type = values.get("ProductType") or "unknown"
        return PhoneStatus(
            name=values.get("DeviceName") or "unknown",
            model=f"{lockdown.display_name or 'iPhone'} ({product_type})",
            ios_version=lockdown.product_version,
            udid=values.get("UniqueDeviceID") or "unknown",
            total_bytes=int(info.get("FSTotalBytes", 0)),
            free_bytes=int(info.get("FSFreeBytes", 0)),
            photo_folders=photo_folders,
        )
