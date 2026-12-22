// SPDX-License-Identifier: MIT
// Shared guard for the removable application and its DarwinBoot driver.
// Do not enumerate disks, search fallback filesystems or infer USB from a partition label.
#include <Library/DevicePathLib.h>
#include <Protocol/DevicePath.h>
#include <Protocol/BlockIo.h>

typedef struct {
  EFI_DEVICE_PATH_PROTOCOL *Path;
  EFI_DEVICE_PATH_PROTOCOL *UsbNode;
  UINTN                     Hops;
  UINT32                    Port;
  UINT64                    MemoryBase;
} CRD_MEDIA;

STATIC
BOOLEAN
CrdParsePath (EFI_DEVICE_PATH_PROTOCOL *Path, CRD_MEDIA *Media)
{
  EFI_DEVICE_PATH_PROTOCOL *Node;
  BOOLEAN                  Partition;

  ZeroMem (Media, sizeof (*Media));
  Media->Path = Path;
  Partition = FALSE;
  if (!IsDevicePathValid (Path, 4096) || IsDevicePathMultiInstance (Path)) { return FALSE; }
  for (Node = Path; !IsDevicePathEnd (Node); Node = NextDevicePathNode (Node)) {
    if (Partition) { return FALSE; }
    if (DevicePathType (Node) == MESSAGING_DEVICE_PATH) {
      if (DevicePathSubType (Node) == MSG_USB_DP) {
        if (DevicePathNodeLength (Node) != sizeof (USB_DEVICE_PATH)) { return FALSE; }
        Media->Hops++;
        Media->UsbNode = Node;
        Media->Port = (UINT32)((USB_DEVICE_PATH *)Node)->ParentPortNumber + 1;
      } else if ((DevicePathSubType (Node) != MSG_DEVICE_LOGICAL_UNIT_DP) ||
                 (Media->Hops == 0) || (DevicePathNodeLength (Node) != sizeof (DEVICE_LOGICAL_UNIT_DEVICE_PATH)) ||
                 (((DEVICE_LOGICAL_UNIT_DEVICE_PATH *)Node)->Lun != 0)) {
        return FALSE;
      }
    } else if (DevicePathType (Node) == MEDIA_DEVICE_PATH) {
      if ((DevicePathSubType (Node) != MEDIA_HARDDRIVE_DP) ||
          (DevicePathNodeLength (Node) != sizeof (HARDDRIVE_DEVICE_PATH)) ||
          (Media->Hops == 0)) { return FALSE; }
      Partition = TRUE;
    } else if ((Media->Hops != 0) || ((DevicePathType (Node) != HARDWARE_DEVICE_PATH) &&
                                     (DevicePathType (Node) != ACPI_DEVICE_PATH))) {
      return FALSE;
    } else if ((DevicePathType (Node) == HARDWARE_DEVICE_PATH) &&
               (DevicePathSubType (Node) == HW_MEMMAP_DP)) {
      MEMMAP_DEVICE_PATH *Mem = (MEMMAP_DEVICE_PATH *)Node;
      if (DevicePathNodeLength (Node) != sizeof (*Mem)) { return FALSE; }
      if ((Mem->MemoryType == EfiMemoryMappedIO) && (Mem->EndingAddress >= Mem->StartingAddress) &&
          (Mem->EndingAddress - Mem->StartingAddress >= 0x7fff) &&
          (DevicePathType (NextDevicePathNode (Node)) == MESSAGING_DEVICE_PATH) &&
          (DevicePathSubType (NextDevicePathNode (Node)) == MSG_USB_DP)) {
        Media->MemoryBase = Mem->StartingAddress;
      }
    }
  }
  return Partition;
}

STATIC
BOOLEAN
CrdTagPresent (EFI_HANDLE Volume)
{
  EFI_SIMPLE_FILE_SYSTEM_PROTOCOL *Fs;
  EFI_FILE_PROTOCOL               *Root;
  EFI_FILE_PROTOCOL               *File;
  EFI_STATUS                      Status;
  UINT8                           Tag[9];
  UINTN                           Bytes;

  Status = gBS->HandleProtocol (Volume, &gEfiSimpleFileSystemProtocolGuid, (VOID **)&Fs);
  if (EFI_ERROR (Status) || EFI_ERROR (Fs->OpenVolume (Fs, &Root))) { return FALSE; }
  Status = Root->Open (Root, &File, L"\\EFI\\UniXNU\\acer-crd.tag", EFI_FILE_MODE_READ, 0);
  Root->Close (Root);
  if (EFI_ERROR (Status)) { return FALSE; }
  Bytes = sizeof (Tag);
  Status = File->Read (File, &Bytes, Tag);
  File->Close (File);
  return !EFI_ERROR (Status) && (Bytes == 8) && (CompareMem (Tag, "CRDESP01", 8) == 0);
}

STATIC
BOOLEAN
CrdCheckMedia (EFI_HANDLE ImageHandle, EFI_HANDLE Expected, CRD_MEDIA *Media)
{
  EFI_LOADED_IMAGE_PROTOCOL *Loaded;
  EFI_BLOCK_IO_PROTOCOL     *Block;
  EFI_DEVICE_PATH_PROTOCOL  *Path;
  EFI_HANDLE                Volume;

  if (EFI_ERROR (gBS->HandleProtocol (ImageHandle, &gEfiLoadedImageProtocolGuid, (VOID **)&Loaded))) { return FALSE; }
  Volume = Loaded->DeviceHandle;
  if ((Volume == NULL) || ((Expected != NULL) && (Volume != Expected)) ||
      EFI_ERROR (gBS->HandleProtocol (Volume, &gEfiDevicePathProtocolGuid, (VOID **)&Path)) ||
      !CrdParsePath (Path, Media) ||
      EFI_ERROR (gBS->HandleProtocol (Volume, &gEfiBlockIoProtocolGuid, (VOID **)&Block)) ||
      (Block->Media == NULL) || !Block->Media->MediaPresent || !Block->Media->LogicalPartition) { return FALSE; }
  return CrdTagPresent (Volume);
}
