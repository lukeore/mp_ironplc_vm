"""Errors raised by the ironplc MicroPython runtime."""


class IronplcError(Exception):
    """Base class for all errors raised by this module."""

    v_code = None


class ContainerError(IronplcError):
    """The bytes are not a valid .iplc container (V6002)."""

    v_code = "V6002"


class UnsupportedError(IronplcError):
    """The container uses a feature outside the supported language surface.

    Raised at load time, per the pyruntime spec's load-time rejection rule.
    """

    v_code = None


class Trap(IronplcError):
    """A VM trap. Carries the V-code from the VM error-code registry."""

    def __init__(self, v_code, message):
        self.v_code = v_code
        IronplcError.__init__(self, "%s - %s" % (v_code, message))
