/* Demo shared library.  Build twice with different LIB_VERSION values so the
 * two builds produce different inodes when swapped over the same path. */
#ifndef LIB_VERSION
#define LIB_VERSION 1
#endif

int lib_version(void) { return LIB_VERSION; }

const char *lib_message(void) {
#if LIB_VERSION == 1
    return "libdemo v1 - original build";
#else
    return "libdemo v2 - patched build";
#endif
}
