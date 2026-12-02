"""Install the parser process's irreversible Linux syscall filter before reading document bytes."""

import ctypes
import errno

# Files have already been opened by the parent: stdin, the bounded output, and /dev/null.
# Native libraries may allocate memory, tell time and synchronize. No open, socket, clone,
# exec, ptrace, ioctl or filesystem mutation operations are admitted.
_ALLOWED = (
    "read",
    "write",
    "close",
    "fstat",
    "lseek",
    "brk",
    "mmap",
    "mmap2",
    "munmap",
    "mremap",
    "mprotect",
    "madvise",
    "futex",
    "futex_time64",
    "clock_gettime",
    "clock_gettime64",
    "gettimeofday",
    "getpid",
    "gettid",
    "getrandom",
    "rt_sigaction",
    "rt_sigprocmask",
    "rt_sigreturn",
    "sigaltstack",
    "restart_syscall",
    "exit",
    "exit_group",
)


def restrict_worker() -> None:
    library = ctypes.CDLL("libseccomp.so.2")
    library.seccomp_init.argtypes = [ctypes.c_uint32]
    library.seccomp_init.restype = ctypes.c_void_p
    library.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    library.seccomp_syscall_resolve_name.restype = ctypes.c_int
    library.seccomp_rule_add.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_int,
        ctypes.c_uint,
    ]
    library.seccomp_rule_add.restype = ctypes.c_int
    library.seccomp_load.argtypes = [ctypes.c_void_p]
    library.seccomp_load.restype = ctypes.c_int
    library.seccomp_release.argtypes = [ctypes.c_void_p]
    library.seccomp_release.restype = None

    # SCMP_ACT_ERRNO(EPERM); libseccomp sets no_new_privs on load by default.
    context = library.seccomp_init(0x00050000 | errno.EPERM)
    if not context:
        raise OSError("Could not initialize parser confinement.")
    try:
        for name in _ALLOWED:
            number = library.seccomp_syscall_resolve_name(name.encode("ascii"))
            # Some architectures use alternative syscall names (e.g. mmap2 or clock_gettime64).
            if number >= 0 and library.seccomp_rule_add(context, 0x7FFF0000, number, 0) != 0:
                raise OSError("Could not initialize a parser syscall rule.")
        if library.seccomp_load(context) != 0:
            raise OSError("The kernel could not confine the parser.")
    finally:
        library.seccomp_release(context)
