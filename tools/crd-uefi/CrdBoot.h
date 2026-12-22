// SPDX-License-Identifier: MIT
// Included by DarwinBoot.c after ReadFile and GetMap. No device register accesses.
#include "CrdMedia.h"
#include <Guid/NonDiscoverableDevice.h>
#include <Protocol/NonDiscoverableDevice.h>
#include <Protocol/PciIo.h>
#include <Protocol/Usb2HostController.h>
#include <Protocol/I2cMaster.h>
#include <Protocol/IoMmu.h>

STATIC
EFI_FILE_PROTOCOL *
CrdOpenLog (EFI_HANDLE Volume)
{
  EFI_SIMPLE_FILE_SYSTEM_PROTOCOL *Fs;
  EFI_FILE_PROTOCOL               *Root;
  EFI_FILE_PROTOCOL               *File;
  EFI_STATUS                      Status;

  Status = gBS->HandleProtocol (Volume, &gEfiSimpleFileSystemProtocolGuid, (VOID **)&Fs);
  if (EFI_ERROR (Status) || EFI_ERROR (Fs->OpenVolume (Fs, &Root))) { return NULL; }
  Status = Root->Open (Root, &File, L"\\EFI\\UniXNU\\crd-boot.log",
                       EFI_FILE_MODE_READ | EFI_FILE_MODE_WRITE | EFI_FILE_MODE_CREATE, 0);
  Root->Close (Root);
  if (EFI_ERROR (Status)) { return NULL; }
  if (EFI_ERROR (File->SetPosition (File, MAX_UINT64))) { File->Close (File); return NULL; }
  return File;
}

STATIC
VOID
EFIAPI
CrdLog (EFI_FILE_PROTOCOL *Log, CONST CHAR8 *Format, ...)
{
  CHAR8 Line[512];
  VA_LIST Args;
  UINTN Length;
  UINTN Written;

  if (Log == NULL) { return; }
  VA_START (Args, Format);
  Length = AsciiVSPrint (Line, sizeof (Line) - 2, Format, Args);
  VA_END (Args);
  Line[Length++] = '\r';
  Line[Length++] = '\n';
  Written = Length;
  if (EFI_ERROR (Log->Write (Log, &Written, Line)) || (Written != Length)) {
    Print (L"CRD: ESP log write failed\n");
  }
}

STATIC
VOID
CrdFlushLog (EFI_FILE_PROTOCOL *Log)
{
  if ((Log != NULL) && EFI_ERROR (Log->Flush (Log))) { Print (L"CRD: ESP log flush failed\n"); }
}

STATIC
VOID
CrdLogMap (EFI_FILE_PROTOCOL *Log)
{
  EFI_MEMORY_DESCRIPTOR *Map;
  EFI_MEMORY_DESCRIPTOR *Desc;
  UINTN Capacity, Size, Key, Stride, Offset, Index;
  STATIC CONST UINT64 Regions[] = { 0x00b80000, 0x15000000 };
  STATIC CONST CHAR8 *CONST Names[] = { "I2C1", "APPS-SMMU" };
  BOOLEAN Seen[ARRAY_SIZE (Regions)] = { FALSE, FALSE };
  EFI_STATUS Status;

  if (Log == NULL) { return; }
  Map = NULL;
  Capacity = 0;
  Status = GetMap (&Map, &Capacity, &Size, &Key, &Stride);
  if (!EFI_ERROR (Status) && (Stride >= sizeof (*Map))) {
    CrdLog (Log, "map pre-allocation descriptors=%Lu stride=%Lu", (UINT64)(Size / Stride), (UINT64)Stride);
    for (Offset = 0; Offset + Stride <= Size; Offset += Stride) {
      Desc = (EFI_MEMORY_DESCRIPTOR *)((UINT8 *)Map + Offset);
      CrdLog (Log, "mem type=%u pa=0x%Lx pages=0x%Lx attr=0x%Lx",
              Desc->Type, Desc->PhysicalStart, Desc->NumberOfPages, Desc->Attribute);
      for (Index = 0; Index < ARRAY_SIZE (Regions); Index++) {
        if ((Desc->PhysicalStart <= Regions[Index]) &&
            ((Regions[Index] - Desc->PhysicalStart) / EFI_PAGE_SIZE < Desc->NumberOfPages)) {
          Seen[Index] = TRUE;
          CrdLog (Log, "%a pa=0x%Lx map-type=%u attr=0x%Lx", Names[Index], Regions[Index],
                  Desc->Type, Desc->Attribute);
        }
      }
    }
    for (Index = 0; Index < ARRAY_SIZE (Regions); Index++) {
      if (!Seen[Index]) { CrdLog (Log, "%a pa=0x%Lx absent-from-map", Names[Index], Regions[Index]); }
    }
  } else {
    CrdLog (Log, "map unavailable status=%r", Status);
  }
  if (Map != NULL) { FreePool (Map); }
}

STATIC
VOID
CrdLogProtocol (EFI_FILE_PROTOCOL *Log, CONST CHAR8 *Name, EFI_GUID *Guid)
{
  UINTN Count;
  EFI_HANDLE *Handles;
  EFI_STATUS Status;

  Count = 0;
  Handles = NULL;
  Status = gBS->LocateHandleBuffer (ByProtocol, Guid, NULL, &Count, &Handles);
  CrdLog (Log, "protocol %a status=%r handles=%Lu", Name, Status, (UINT64)Count);
  if (Handles != NULL) { FreePool (Handles); }
}

STATIC
UINT64
CrdResource (CONST EFI_ACPI_ADDRESS_SPACE_DESCRIPTOR *Res)
{
  if ((Res == NULL) || (Res->Desc != ACPI_ADDRESS_SPACE_DESCRIPTOR) ||
      (Res->Len != sizeof (*Res) - 3) || (Res->ResType != ACPI_ADDRESS_SPACE_TYPE_MEM) ||
      (Res->AddrLen < 0x8000) || (Res->AddrTranslationOffset != 0)) { return 0; }
  return Res->AddrRangeMin;
}

STATIC
UINT64
CrdSelectBase (UINT64 DevicePath, UINT64 NonDiscoverable, UINT64 Bar)
{
  UINT64 Base = DevicePath ? DevicePath : (NonDiscoverable ? NonDiscoverable : Bar);
  if ((NonDiscoverable && (NonDiscoverable != Base)) || (Bar && (Bar != Base))) { return 0; }
  // Only URS0, URS1 and URS2 agree across this machine's DSDT and the CRD DTS.
  return ((Base == 0x0a600000) || (Base == 0x0a800000) || (Base == 0x0a000000)) ? Base : 0;
}

STATIC
UINT64
CrdUsbBase (EFI_FILE_PROTOCOL *Log, CRD_MEDIA *Media)
{
  EFI_DEVICE_PATH_PROTOCOL *Node;
  EFI_HANDLE Controller;
  NON_DISCOVERABLE_DEVICE *Device;
  EFI_PCI_IO_PROTOCOL *Pci;
  VOID *Resources;
  UINT64 NonDiscoverable, Bar;
  EFI_STATUS Status;

  for (Node = Media->Path; !IsDevicePathEnd (Node); Node = NextDevicePathNode (Node)) {
    CrdLog (Log, "boot-path type=%u sub=%u bytes=%u", (UINT32)DevicePathType (Node),
            (UINT32)DevicePathSubType (Node), (UINT32)DevicePathNodeLength (Node));
  }
  if ((Media->Hops != 1) || (Media->Port > 255)) { return 0; }
  Node = Media->Path;
  Status = gBS->LocateDevicePath (&gEfiUsb2HcProtocolGuid, &Node, &Controller);
  CrdLog (Log, "USB host path status=%r exact=%u", Status, (UINT32)(Node == Media->UsbNode));
  if (EFI_ERROR (Status) || (Node != Media->UsbNode)) { return 0; }

  // Consult only descriptors on the matched host. Never scan or probe any BAR.
  NonDiscoverable = 0;
  Bar = 0;
  if (!EFI_ERROR (gBS->HandleProtocol (Controller, &gEdkiiNonDiscoverableDeviceProtocolGuid, (VOID **)&Device))) {
    if (!Device->Type || !CompareGuid (Device->Type, &gEdkiiNonDiscoverableXhciDeviceGuid)) { return 0; }
    NonDiscoverable = CrdResource (Device->Resources);
    CrdLog (Log, "USB host DMA type=%u", (UINT32)Device->DmaType);
    if (!NonDiscoverable || (Device->DmaType != NonDiscoverableDeviceDmaTypeCoherent)) { return 0; }
  }
  if (!EFI_ERROR (gBS->HandleProtocol (Controller, &gEfiPciIoProtocolGuid, (VOID **)&Pci)) &&
      (Pci->GetBarAttributes != NULL)) {
    Resources = NULL;
    Status = Pci->GetBarAttributes (Pci, 0, NULL, &Resources);
    if (!EFI_ERROR (Status) && Resources) {
      Bar = CrdResource (Resources);
      FreePool (Resources);
      if (!Bar) { return 0; }
    }
    CrdLog (Log, "USB BAR0 descriptor status=%r", Status);
  }
  CrdLog (Log, "USB host resource path=0x%Lx nondiscoverable=0x%Lx bar0=0x%Lx",
          Media->MemoryBase, NonDiscoverable, Bar);
  return CrdSelectBase (Media->MemoryBase, NonDiscoverable, Bar);
}

STATIC
EFI_STATUS
CrdAppendArgs (CHAR8 *Cmd, UINTN Capacity, UINT64 Hz, UINT64 Base, UINT32 Port)
{
  CHAR8 Suffix[80];
  UINTN Used;

  if ((Hz == 0) || (Hz > MAX_UINT32) || AsciiStrStr (Cmd, "crd-xhci") ||
      AsciiStrStr (Cmd, "crd-port") || AsciiStrStr (Cmd, "timebase-hz")) { return EFI_INVALID_PARAMETER; }
  Used = AsciiSPrint (Suffix, sizeof (Suffix), " timebase-hz=%Lu", Hz);
  if (Base) {
    AsciiSPrint (Suffix + Used, sizeof (Suffix) - Used, " crd-xhci=0x%Lx crd-port=%u", Base, Port);
  }
  if (AsciiStrLen (Cmd) + AsciiStrLen (Suffix) >= Capacity) { return EFI_BAD_BUFFER_SIZE; }
  return AsciiStrCatS (Cmd, Capacity, Suffix);
}

STATIC
EFI_STATUS
CrdPrepare (EFI_FILE_PROTOCOL *Log, CRD_MEDIA *Media, CHAR8 *Cmd, UINTN Capacity)
{
  UINT64 Hz = READ_SYSREG (cntfrq_el0);
  UINT64 Base;
  EFI_TIME Time;

  CrdLog (Log, "crd-boot-v1 begin el=%u ticks=%Lu cntfrq=%Lu midr=0x%Lx mpidr=0x%Lx",
          (UINT32)(DarwinCurrentEl () >> 2), READ_SYSREG (cntvct_el0), Hz,
          READ_SYSREG (midr_el1), READ_SYSREG (mpidr_el1));
  if (!EFI_ERROR (gST->RuntimeServices->GetTime (&Time, NULL))) {
    CrdLog (Log, "rtc=%04u-%02u-%02uT%02u:%02u:%02u", (UINT32)Time.Year, (UINT32)Time.Month,
            (UINT32)Time.Day, (UINT32)Time.Hour, (UINT32)Time.Minute, (UINT32)Time.Second);
  }
  CrdLogProtocol (Log, "USB2_HC", &gEfiUsb2HcProtocolGuid);
  CrdLogProtocol (Log, "I2C_MASTER", &gEfiI2cMasterProtocolGuid);
  CrdLogProtocol (Log, "IOMMU", &gEdkiiIoMmuProtocolGuid);
  CrdLog (Log, "I2C and SMMU registers untouched; DMA translation after EBS unknown");
  Base = CrdUsbBase (Log, Media);
  Print (L"CRD: USB hops=%u port=%u xHCI=0x%lx CNTFRQ=%lu\n",
         (UINT32)Media->Hops, Media->Port, Base, Hz);
  CrdLog (Log, "USB hops=%u port=%u xhci=0x%Lx state=%a", (UINT32)Media->Hops,
          Media->Port, Base, Base ? "matched" : "unresolved-no-handoff");
  CrdFlushLog (Log);
  CrdLogMap (Log);
  return CrdAppendArgs (Cmd, Capacity, Hz, Base, Media->Port);
}
