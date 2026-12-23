/*
 * SwanStationUWP - the libchdr calls the achievements' disc hash needs (ra/chd_reader.c), found in the core's DLL.
 * The frontend does not carry libchdr: the core does, and exports these five (src/libretro/chd_export.cpp in the core,
 * added by tools/patches/SSXBOX.patch), as the PS5 build finds them renamed in the core's object.
 * SPDX-License-Identifier: GPL-3.0-or-later
 */
#include <windows.h>

#include "libchdr/chd.h"

/* The core is a package library: loaded again it is the same module, so asking here costs a reference count. */
static FARPROC core_symbol(const char *name)
{
    HMODULE core = LoadPackagedLibrary(L"swanstation_libretro.dll", 0);
    return core ? GetProcAddress(core, name) : NULL;
}

chd_error swanstation_chd_open(const char *filename, int mode, chd_file *parent, chd_file **chd)
{
    static chd_error (*fn)(const char *, int, chd_file *, chd_file **);
    if (!fn)
        *(FARPROC *)&fn = core_symbol("swanstation_chd_open");
    return fn ? fn(filename, mode, parent, chd) : CHDERR_INVALID_FILE;
}

void swanstation_chd_close(chd_file *chd)
{
    static void (*fn)(chd_file *);
    if (!fn)
        *(FARPROC *)&fn = core_symbol("swanstation_chd_close");
    if (fn)
        fn(chd);
}

chd_error swanstation_chd_read(chd_file *chd, uint32_t hunknum, void *buffer)
{
    static chd_error (*fn)(chd_file *, uint32_t, void *);
    if (!fn)
        *(FARPROC *)&fn = core_symbol("swanstation_chd_read");
    return fn ? fn(chd, hunknum, buffer) : CHDERR_INVALID_FILE;
}

const chd_header *swanstation_chd_get_header(chd_file *chd)
{
    static const chd_header *(*fn)(chd_file *);
    if (!fn)
        *(FARPROC *)&fn = core_symbol("swanstation_chd_get_header");
    return fn ? fn(chd) : NULL;
}

chd_error swanstation_chd_get_metadata(chd_file *chd, uint32_t searchtag, uint32_t searchindex, void *output,
                                       uint32_t outputlen, uint32_t *resultlen, uint32_t *resulttag,
                                       uint8_t *resultflags)
{
    static chd_error (*fn)(chd_file *, uint32_t, uint32_t, void *, uint32_t, uint32_t *, uint32_t *, uint8_t *);
    if (!fn)
        *(FARPROC *)&fn = core_symbol("swanstation_chd_get_metadata");
    return fn ? fn(chd, searchtag, searchindex, output, outputlen, resultlen, resulttag, resultflags)
              : CHDERR_INVALID_FILE;
}
