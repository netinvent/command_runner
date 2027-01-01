#! /usr/bin/env python
#  -*- coding: utf-8 -*-
#
# This file is part of command_runner module

"""
command_runner is a quick tool to launch commands from Python, get exit code
and output, and handle most errors that may happen

Versioning semantics:
    Major version: backward compatibility breaking changes
    Minor version: New functionality
    Patch version: Backwards compatible bug fixes

"""

__intname__ = "command_runner"
__author__ = "Orsiris de Jong"
__copyright__ = "Copyright (C) 2015-2026 Orsiris de Jong for NetInvent"
__licence__ = "BSD 3 Clause"
__version__ = "2.0.0.dev0"
__build__ = "2026122401"
__compat__ = "python3.6+"

import os
import queue
import shlex
import subprocess
import sys
import threading
import traceback
from concurrent.futures import Future
from datetime import datetime
from functools import wraps
from logging import getLogger
from time import monotonic, sleep
from typing import Union, Optional, List, Tuple, Any, Callable

# Avoid checking os type numerous times
os_name = os.name


# Don't bother with an ImportError since we need command_runner to work without dependencies
try:
    import psutil

    # Also make sure we directly import priority classes so we can reuse them
    if os_name == "nt":
        from psutil import (
            # ABOVE_NORMAL_PRIORITY_CLASS,
            BELOW_NORMAL_PRIORITY_CLASS,
            HIGH_PRIORITY_CLASS,
            IDLE_PRIORITY_CLASS,
            NORMAL_PRIORITY_CLASS,
            REALTIME_PRIORITY_CLASS,
        )
        from psutil import (
            IOPRIO_HIGH,
            IOPRIO_NORMAL,
            IOPRIO_LOW,
            # IOPRIO_VERYLOW,
        )
    else:
        from psutil import (
            IOPRIO_CLASS_BE,
            IOPRIO_CLASS_IDLE,
            # IOPRIO_CLASS_NONE,
            IOPRIO_CLASS_RT,
        )
except (ImportError, AttributeError):
    if os_name == "nt":
        BELOW_NORMAL_PRIORITY_CLASS = 16384
        HIGH_PRIORITY_CLASS = 128
        NORMAL_PRIORITY_CLASS = 32
        REALTIME_PRIORITY_CLASS = 256
        IDLE_PRIORITY_CLASS = 64
        IOPRIO_HIGH = 3
        IOPRIO_NORMAL = 2
        IOPRIO_LOW = 1
    else:
        IOPRIO_CLASS_IDLE = 3
        IOPRIO_CLASS_BE = 2
        IOPRIO_CLASS_RT = 1


# Python < 3.7 does not have priorities defined in subprocess module, but psutil has
# Since Windows and Linux use different possible values, let's simplify things by
# allowing 5 process priorities: verylow (idle), low, normal, high, rt
# and 3 process io priorities: low, normal, high
# For IO, rt == high
if os_name == "nt":
    PRIORITIES = {
        "process": {
            "verylow": IDLE_PRIORITY_CLASS,
            "low": BELOW_NORMAL_PRIORITY_CLASS,
            "normal": NORMAL_PRIORITY_CLASS,
            "high": HIGH_PRIORITY_CLASS,
            "rt": REALTIME_PRIORITY_CLASS,
        },
        "io": {
            "low": IOPRIO_LOW,
            "normal": IOPRIO_NORMAL,
            "high": IOPRIO_HIGH,
        },
    }
else:
    PRIORITIES = {
        "process": {
            "verylow": 20,
            "low": 15,
            "normal": 0,
            "high": -15,
            "rt": -20,
        },
        "io": {
            "low": IOPRIO_CLASS_IDLE,
            "normal": IOPRIO_CLASS_BE,
            "high": IOPRIO_CLASS_RT,
        },
    }


try:
    import signal
except ImportError:
    pass

TimeoutExpired = subprocess.TimeoutExpired


class InterruptGetOutput(BaseException):
    """
    Make sure we get the current output when process is stopped mid-execution
    """

    def __init__(self, output, *args, **kwargs):
        self._output = output
        super().__init__(*args, **kwargs)

    @property
    def output(self):
        return self._output


class KbdInterruptGetOutput(InterruptGetOutput):
    """
    Make sure we get the current output when KeyboardInterrupt is made
    """


class StopOnInterrupt(InterruptGetOutput):
    """
    Make sure we get the current output when optional stop_on function execution returns True
    """


### BEGIN DIRECT IMPORT FROM ofunctions.threading
def call_with_future(fn, future, args, kwargs):
    """
    Threading a function with return info using Future
    from https://stackoverflow.com/a/19846691/2635443

    Example:

    @threaded
    def somefunc(arg):
        return 'arg was %s' % arg


    thread = somefunc('foo')
    while thread.done() is False:
        time.sleep(1)

    print(thread.result())
    """
    try:
        result = fn(*args, **kwargs)
        future.set_result(result)
    except Exception as exc:
        future.set_exception(exc)


def threaded(fn):
    """
    @threaded wrapper in order to thread any function

    @wraps decorator sole purpose is for function.__name__ to be the real function
    instead of 'wrapper'

    """

    @wraps(fn)
    def wrapper(*args, **kwargs):
        if kwargs.pop("__no_threads", False):
            return fn(*args, **kwargs)
        future = Future()
        thread = threading.Thread(
            target=call_with_future, args=(fn, future, args, kwargs)
        )
        thread.daemon = True
        thread.start()
        return future

    return wrapper


### END DIRECT IMPORT FROM ofunctions.threading


logger = getLogger(__intname__)
PIPE = subprocess.PIPE


def _validate_process_priority(
    priority,  # type: Union[int, str]
):
    # type: (...) -> int
    """
    Check if priority int is valid
    """

    def _raise_prio_error(priority, reason):
        raise ValueError(
            "Priority not valid ({}): {}. Please use one of {}".format(
                reason, priority, ", ".join(list(PRIORITIES["process"].keys()))
            )
        )

    if isinstance(priority, int):
        if os_name == "nt":
            _raise_prio_error(priority, "windows does not accept ints as priority")
        if -20 <= priority <= 20:
            _raise_prio_error(priority, "priority out of range")
    elif isinstance(priority, str):
        try:
            priority = PRIORITIES["process"][priority.lower()]
        except KeyError:
            _raise_prio_error(priority, "priority does not exist")
    return priority


def _validate_io_priority(
    priority,  # type: str
):
    # type: (...) -> int
    """
    Check if io priority is valid
    """
    try:
        return PRIORITIES["io"][priority.lower()]
    except (AttributeError, KeyError):
        raise ValueError(
            "Bogus io priority given: {}. Please use one of {}".format(
                priority, ", ".join(list(PRIORITIES["io"].keys()))
            )
        )


def _set_priority(
    pid,  # type: int
    priority,  # type: Union[int, str]
    priority_type,  # type: str
):
    """
    Set process and / or io prioritie
    """
    priority = priority.lower()

    if priority_type == "process":
        _priority = _validate_process_priority(priority)
        psutil.Process(pid).nice(_priority)
    elif priority_type == "io":
        psutil.Process(pid).ionice(_validate_io_priority(priority))
    else:
        raise ValueError("Bogus priority type given.")


def set_priority(
    pid,  # type: int
    priority,  # type: Union[int, str]
):
    """
    Shorthand for _set_priority
    """
    _set_priority(pid, priority, "process")


def set_io_priority(
    pid,  # type: int
    priority,  # type: str
):
    """
    Shorthand for _set_priority
    """
    _set_priority(pid, priority, "io")


def to_encoding(
    process_output,  # type: Union[str, bytes]
    encoding,  # type: Optional[str]
    errors,  # type: str
):
    # type: (...) -> str
    """
    Convert bytes output to string and handles conversion errors
    Variation of ofunctions.string_handling.safe_string_convert
    """

    if not encoding:
        return process_output

    if isinstance(process_output, bytes):
        try:
            process_output = process_output.decode(encoding, errors=errors)
        except TypeError:
            try:
                # handle TypeError: don't know how to handle UnicodeDecodeError in error callback
                process_output = process_output.decode(encoding, errors="ignore")
            except (ValueError, TypeError):
                # What happens when str cannot be concatenated
                logger.error("Output cannot be captured {}".format(process_output))
    elif process_output is None:
        # We deal with strings. Alter output string to avoid NoneType errors
        process_output = ""
    return process_output


def kill_childs_mod(
    pid=None,  # type: int
    itself=False,  # type: bool
    soft_kill=False,  # type: bool
):
    # type: (...) -> bool
    """
    Inline version of ofunctions.kill_childs that has no hard dependency on psutil

    Kills all children of pid (current pid can be obtained with os.getpid())
    If no pid given current pid is taken
    Good idea when using multiprocessing, is to call with atexit.register(ofunctions.kill_childs, os.getpid(),)

    Beware: MS Windows does not maintain a process tree, so child dependencies are computed on the fly
    Knowing this, orphaned processes (where parent process died) cannot be found and killed this way

    Prefer using process.send_signal() in favor of process.kill() to avoid race conditions when PID was reused too fast

    :param pid: Which pid tree we'll kill
    :param itself: Should parent be killed too ?
    """
    sig = None

    ### BEGIN COMMAND_RUNNER MOD
    if "psutil" not in sys.modules:
        logger.error(
            "No psutil module present. Can only kill direct pids, not child subtree."
        )
    if "signal" not in sys.modules:
        logger.error(
            "No signal module present. Using direct psutil kill API which might have race conditions when PID is reused too fast."
        )
    else:
        """
        Warning: There are only a couple of signals supported on Windows platform

        Extract from signal.valid_signals():

        Windows / Python 3.9-64
        {<Signals.SIGINT: 2>, <Signals.SIGILL: 4>, <Signals.SIGFPE: 8>, <Signals.SIGSEGV: 11>, <Signals.SIGTERM: 15>, <Signals.SIGBREAK: 21>, <Signals.SIGABRT: 22>}

        Linux / Python 3.8-64
        {<Signals.SIGHUP: 1>, <Signals.SIGINT: 2>, <Signals.SIGQUIT: 3>, <Signals.SIGILL: 4>, <Signals.SIGTRAP: 5>, <Signals.SIGABRT: 6>, <Signals.SIGBUS: 7>, <Signals.SIGFPE: 8>, <Signals.SIGKILL: 9>, <Signals.SIGUSR1: 10>, <Signals.SIGSEGV: 11>, <Signals.SIGUSR2: 12>, <Signals.SIGPIPE: 13>, <Signals.SIGALRM: 14>, <Signals.SIGTERM: 15>, 16, <Signals.SIGCHLD: 17>, <Signals.SIGCONT: 18>, <Signals.SIGSTOP: 19>, <Signals.SIGTSTP: 20>, <Signals.SIGTTIN: 21>, <Signals.SIGTTOU: 22>, <Signals.SIGURG: 23>, <Signals.SIGXCPU: 24>, <Signals.SIGXFSZ: 25>, <Signals.SIGVTALRM: 26>, <Signals.SIGPROF: 27>, <Signals.SIGWINCH: 28>, <Signals.SIGIO: 29>, <Signals.SIGPWR: 30>, <Signals.SIGSYS: 31>, <Signals.SIGRTMIN: 34>, 35, 36, 37, 38, 39, 40, 41, 42, 43, 44, 45, 46, 47, 48, 49, 50, 51, 52, 53, 54, 55, 56, 57, 58, 59, 60, 61, 62, 63, <Signals.SIGRTMAX: 64>}

        A ValueError will be raised in any other case. Note that not all systems define the same set of signal names;
        an AttributeError will be raised if a signal name is not defined as SIG* module level constant.
        """
        try:
            if not soft_kill and hasattr(signal, "SIGKILL"):
                # Don't bother to make pylint go crazy on Windows
                # pylint: disable=E1101
                sig = signal.SIGKILL
            else:
                sig = signal.SIGTERM
        except NameError:
            sig = None
    ### END COMMAND_RUNNER MOD

    def _process_killer(
        process,  # type: Union[subprocess.Popen, psutil.Process]
        sig,  # type: signal.valid_signals
        soft_kill,  # type: bool
    ):
        # (...) -> None
        """
        Simple abstract process killer that works with signals in order to avoid reused PID race conditions
        and can prefers using terminate than kill
        """
        if sig:
            try:
                process.send_signal(sig)
            # psutil.NoSuchProcess might not be available, let's be broad
            # pylint: disable=W0703
            except Exception:
                pass
        else:
            if soft_kill:
                process.terminate()
            else:
                process.kill()

    try:
        current_process = psutil.Process(pid)
    # psutil.NoSuchProcess might not be available, let's be broad
    # pylint: disable=W0703
    except Exception:
        if itself:
            ### BEGIN COMMAND_RUNNER MOD
            try:
                os.kill(
                    pid, 15
                )  # 15 being signal.SIGTERM or SIGKILL depending on the platform
            except OSError as exc:
                if os_name == "nt":
                    # We'll do an ugly hack since os.kill() has some pretty big caveats on Windows
                    # where we can get Access Denied
                    os.system("taskkill /F /pid {}".format(pid))
                else:
                    logger.error(
                        "Could not properly kill process with pid {}: {}".format(
                            pid,
                            to_encoding(exc.__str__(), "utf-8", "backslashreplace"),
                        )
                    )
                raise
            ### END COMMAND_RUNNER MOD
        return False
    else:
        ### BEGIN COMMAND_RUNNER MOD
        try:
            children = current_process.children(recursive=True)
        # Process may finish by itself while we're looking for its childs, in which case psutil.NoSuchProcess is raised
        # pylint: disable=W0703
        except Exception:
            logger.debug("Cannot list childs of pid {}".format(pid), exc_info=True)
            children = []
        for child in children:
            _process_killer(child, sig, soft_kill)
        ### END COMMAND_RUNNER MOD

        if itself:
            _process_killer(current_process, sig, soft_kill)
        return True


def command_runner(
    command,  # type: Union[str, List[str]]
    valid_exit_codes=False,  # type: Union[List[int], bool]
    timeout=3600,  # type: Optional[int]
    shell=False,  # type: bool
    encoding=None,  # type: Optional[Union[str, bool]]
    stdin=None,  # type: Optional[Union[int, str, Callable, queue.Queue]]
    stdout=None,  # type: Optional[Union[int, str, Callable, queue.Queue]]
    stderr=None,  # type: Optional[Union[int, str, Callable, queue.Queue]]
    no_close_queues=False,  # type: Optional[bool]
    windows_no_window=False,  # type: bool
    live_output=False,  # type: bool
    method="monitor",  # type: str
    check_interval=0.05,  # type: float
    stop_on=None,  # type: Optional[Callable]
    on_exit=None,  # type: Optional[Callable]
    process_callback=None,  # type: Optional[Callable]
    split_streams=False,  # type: bool
    silent=False,  # type: bool
    priority=None,  # type: Optional[Union[int, str]]
    io_priority=None,  # type: Optional[str]
    heartbeat=0,  # type: int
    log_replace=None,  # type: Optional[dict]
    **kwargs  # type: Any
):
    # type: (...) -> Union[Tuple[int, Optional[Union[bytes, str]]], Tuple[int, Optional[Union[bytes, str]], Optional[Union[bytes, str]]]]
    """
    Unix & Windows compatible subprocess wrapper that handles output encoding and timeouts
    Newer Python check_output already handles encoding and timeouts, but this one is retro-compatible
    It is still recommended to set cp437 for windows and utf-8 for unix

    Also allows a list of various valid exit codes (ie no error when exit code = arbitrary int)

    command should be a list of strings, eg ['ping', '-c 2', '127.0.0.1']
    command can also be a single string, ex 'ping -c 2 127.0.0.1' if shell=True or if os is Windows

    Accepts all of subprocess.popen arguments

    Whenever we can, we need to avoid shell=True in order to preserve better security
    Avoiding shell=True involves passing absolute paths to executables since we don't have shell PATH environment

    When no stdout option is given, we'll get output into the returned (exit_code, output) tuple
    When stdout = filename or stderr = filename, we'll write output to the given file

    live_output will poll the process for output and show it on screen (output may be non reliable, don't use it if
    your program depends on the commands' stdout output)

    windows_no_window will disable visible window (MS Windows platform only)

    stop_on is an optional function that will stop execution if function returns True

    priority and io_priority can be set to 'low', 'normal' or 'high'
    priority may also be an int from -20 to 20 on Unix

    heartbeat will log a line every heartbeat seconds informing that we're still alive

    Returns a tuple (exit_code, output)
    """

    # Choose default encoding when none set
    # cp437 encoding assures we catch most special characters from cmd.exe
    # Unless encoding=False in which case nothing gets encoded except Exceptions
    error_encoding = "cp437" if os_name == "nt" else "utf-8"
    if encoding is None:
        encoding = error_encoding

    # Fix when unix command was given as single string
    # This is more secure than setting shell=True
    if os_name == "posix":
        if not shell and isinstance(command, str):
            command = shlex.split(command)
        elif shell and isinstance(command, list):
            command = " ".join(command)

    # Longest strings first, so a string which contains another one gets fully replaced
    log_replacements = sorted(
        ((str(k), str(v)) for k, v in (log_replace or {}).items() if str(k)),
        key=lambda x: len(x[0]),
        reverse=True,
    )

    def _log_safe(
        value,  # type: Any
    ):
        # type: (...) -> Any
        """
        Apply log_replace to anything that will be logged
        """
        if not log_replacements:
            return value
        if isinstance(value, (list, tuple)):
            return [_log_safe(x) for x in value]
        value = str(value)
        for k, v in log_replacements:
            value = value.replace(k, v)
        return value

    def _log_error_with_trace(
        message,  # type: str
    ):
        # type: (...) -> None
        """
        Log current exception. Tracebacks contain the exception message, hence they need log_replace too
        """
        if log_replacements:
            trace = _log_safe(traceback.format_exc().rstrip())
            logger.error("{}\n{}".format(message, trace))
        else:
            logger.error(message, exc_info=True)

    # Only use this one in logs and messages, never the real command
    log_command = _log_safe(command)

    # Set default values for kwargs
    errors = kwargs.pop(
        "errors", "backslashreplace"
    )  # Don't let encoding issues make you mad
    universal_newlines = kwargs.pop("universal_newlines", False)
    creationflags = kwargs.pop("creationflags", 0)
    # subprocess.CREATE_NO_WINDOW was added in Python 3.7 for Windows OS only
    if windows_no_window and sys.version_info >= (3, 7) and os_name == "nt":
        # Disable the following pylint error since the code also runs on nt platform, but
        # triggers an error on Unix
        # pylint: disable=E1101
        creationflags = creationflags | subprocess.CREATE_NO_WINDOW
    close_fds = kwargs.pop("close_fds", "posix" in sys.builtin_module_names)

    # Default buffer size. line buffer (1) is deprecated in Python 3.7+
    bufsize = kwargs.pop("bufsize", 16384)

    # Decide whether we write to output variable only (stdout=None), to output variable and stdout (stdout=PIPE)
    # or to output variable and to file (stdout='path/to/file')
    if stdout is None:
        _stdout = PIPE
        stdout_destination = "pipe"
    elif callable(stdout):
        _stdout = PIPE
        stdout_destination = "callback"
    elif isinstance(stdout, queue.Queue):
        _stdout = PIPE
        stdout_destination = "queue"
    elif isinstance(stdout, str):
        # We will send anything to file
        _stdout = open(stdout, "wb")
        stdout_destination = "file"
    elif stdout is False:
        _stdout = subprocess.DEVNULL
        stdout_destination = None
    else:
        # We will send anything to given stdout pipe
        _stdout = stdout
        stdout_destination = "pipe"

    # The only situation where we don't add stderr to stdout is if a specific target file was given
    if callable(stderr):
        _stderr = PIPE
        stderr_destination = "callback"
    elif isinstance(stderr, queue.Queue):
        _stderr = PIPE
        stderr_destination = "queue"
    elif isinstance(stderr, str):
        _stderr = open(stderr, "wb")
        stderr_destination = "file"
    elif stderr is False:
        _stderr = subprocess.DEVNULL
        stderr_destination = None
    elif stderr is not None:
        _stderr = stderr
        stderr_destination = "pipe"
    # Automagically add a pipe so we are sure not to redirect to stdout
    elif split_streams:
        _stderr = PIPE
        stderr_destination = "pipe"
    else:
        _stderr = subprocess.STDOUT
        stderr_destination = "stdout"

    def _read_pipe(
        stream,  # type: io.StringIO
        output_queue,  # type: queue.Queue
        stream_name,  # type: str
    ):
        # type: (...) -> None
        """
        will read from subprocess.PIPE
        Must be threaded since readline() might be blocking on Windows GUI apps
        Lines are sent as (stream_name, line), and (stream_name, None) once the stream is finished

        Partly based on https://stackoverflow.com/a/4896288/2635443
        """

        # WARNING: Depending on the stream type (binary or text), the sentinel character
        # needs to be of the same type, or the iterator won't have an end

        # We also need to check that stream has readline, in case we're writing to files instead of PIPE

        if hasattr(stream, "readline"):
            sentinel_char = "" if hasattr(stream, "encoding") else b""
            for line in iter(stream.readline, sentinel_char):
                output_queue.put((stream_name, line))
            output_queue.put((stream_name, None))
            stream.close()

    def _get_error_output(output_stdout, output_stderr):
        """
        Try to concatenate output for exceptions if possible
        """
        try:
            return output_stdout + output_stderr
        except TypeError:
            if output_stdout:
                return output_stdout
            if output_stderr:
                return output_stderr
            return None

    def _kill_process(
        process,  # type: Union[subprocess.Popen[str], subprocess.Popen]
    ):
        # type: (...) -> None
        """
        Kill process and its children, unless it's already finished
        """
        if process.poll() is None:
            try:
                kill_childs_mod(process.pid, itself=True, soft_kill=False)
            except OSError:
                # Process might have finished in the meantime
                logger.debug("Trace:", exc_info=True)

    def _heartbeat_thread(
        process,  # type: Union[subprocess.Popen[str], subprocess.Popen]
        heartbeat,  # type: int
    ):
        begin_time = datetime.now()
        while True:
            elapsed_time = int((datetime.now() - begin_time).total_seconds())
            if elapsed_time > heartbeat and elapsed_time % heartbeat == 0:
                logger.info("Still running command after %s seconds" % elapsed_time)
            if process.poll() is not None:
                break
            sleep(1)

    def heartbeat_thread(
        process,  # type: Union[subprocess.Popen[str], subprocess.Popen]
        heartbeat,  # type: int
    ):
        """
        Just a shorthand to run the heartbeat thread
        """
        if heartbeat:
            heartbeat_thread = threading.Thread(
                target=_heartbeat_thread,
                args=(
                    process,
                    heartbeat,
                ),
            )
            heartbeat_thread.daemon = True
            heartbeat_thread.start()

    def _stop_process(
        process,  # type: Union[subprocess.Popen[str], subprocess.Popen]
        must_stop,  # type: dict
        reason,  # type: str
    ):
        # type: (...) -> None
        """
        Always give the reason before killing, or else process may be seen as finished without knowing why
        """
        must_stop["value"] = reason
        _kill_process(process)
        must_stop["killed"] = True

    def _stop_on_check_thread(
        process,  # type: Union[subprocess.Popen[str], subprocess.Popen]
        must_stop,  # type: dict
        output_finished,  # type: threading.Event
    ):
        # type: (...) -> None

        """
        Check stop_on while the process runs
        This needs its own thread, so a slow or stuck stop_on function cannot prevent timeout from working
        Checks run until we have the whole output, since childs may still keep it open once the process is finished
        """

        while True:
            try:
                stop_requested = stop_on()
            # pylint: disable=W0718 (broad-exception-caught)
            except BaseException as exc:
                must_stop["exception"] = exc
                # E stands for EXCEPTION IN STOP_ON
                _stop_process(process, must_stop, "E")
                break
            if stop_requested:
                # S stands for STOP_ON RETURNED TRUE
                _stop_process(process, must_stop, "S")
                break
            # We definitely need some wait time here or else we will overload CPU
            if output_finished.wait(check_interval):
                break

    def _start_stop_on_thread(
        process,  # type: Union[subprocess.Popen[str], subprocess.Popen]
    ):
        # type: (...) -> Tuple[dict, threading.Event]
        """
        Start checking stop_on if given
        Returns the stop state, and the event to set once we don't need checks anymore
        """
        must_stop = {"value": False, "killed": False}
        output_finished = threading.Event()

        # We never wait for this thread to finish, since stop_on may be stuck
        if stop_on:
            thread = threading.Thread(
                target=_stop_on_check_thread,
                args=(process, must_stop, output_finished),
            )
            thread.daemon = True  # was setDaemon(True) which has been deprecated
            thread.start()
        return must_stop, output_finished

    def _raise_if_stopped(
        process,  # type: Union[subprocess.Popen[str], subprocess.Popen]
        timeout,  # type: int
        must_stop,  # type: dict
        output,  # type: Union[str, bytes]
    ):
        # type: (...) -> None
        """
        Raise the exception that corresponds to the reason why we stopped the process, if we did
        """
        if must_stop["value"] == "T":
            raise TimeoutExpired(process, timeout, output)
        if must_stop["value"] == "S":
            raise StopOnInterrupt(output)
        if must_stop["value"] == "E":
            raise must_stop["exception"]

    def _poll_process(
        process,  # type: Union[subprocess.Popen[str], subprocess.Popen]
        timeout,  # type: int
        encoding,  # type: str
        errors,  # type: str
    ):
        # type: (...) -> Union[Tuple[int, Optional[str]], Tuple[int, Optional[str], Optional[str]]]
        """
        Process stdout/stderr output polling is only used in live output mode
        since it takes more resources than using communicate()

        Reads from process output pipe until:
        - Timeout is reached, in which case we'll terminate the process
        - Process ends by itself

        Returns an encoded string of the pipe output
        """

        # Only join lines when needed, since concatenating on every line is slow with big outputs
        stdout_lines = []
        stderr_lines = []

        def __get_output():
            # type: (...) -> Tuple[Union[str, bytes], Union[str, bytes]]
            """
            Returns everything received so far
            """
            empty = b"" if encoding is False else ""
            return empty.join(stdout_lines), empty.join(stderr_lines)

        def __check_timeout(
            begin_time,  # type: datetime.timestamp
            timeout,  # type: int
        ):
            # type: (...) -> None
            """
            Simple subfunction to check whether timeout is reached, or stop_on requested to stop
            Since we check this a lot, we put it into a function
            """
            if (
                timeout
                and not must_stop["value"]
                and (datetime.now() - begin_time).total_seconds() > timeout
            ):
                # T stands for TIMEOUT REACHED
                _stop_process(process, must_stop, "T")
            # Don't return while stop_on thread is still killing the process
            if must_stop["value"] and (
                must_stop["killed"] or process.poll() is not None
            ):
                _raise_if_stopped(
                    process, timeout, must_stop, _get_error_output(*__get_output())
                )

        def __process_line(
            stream_name,  # type: str
            line,  # type: Union[str, bytes]
        ):
            # type: (...) -> None
            """
            Send a line to its destination(s) and keep it for the final output
            """
            if stream_name == "stdout":
                destination, target, console = stdout_destination, stdout, sys.stdout
            else:
                destination, target, console = stderr_destination, stderr, sys.stderr

            line = to_encoding(line, encoding, errors)
            if destination == "callback":
                target(line)
            if destination == "queue":
                target.put(line)
            if live_output:
                if encoding is False:
                    # We need to allow binary output too, hence using sys.stdout.buffer instead of sys.stdout
                    console.buffer.write(line)
                else:
                    console.write(line)
            if stream_name == "stderr" and split_streams:
                stderr_lines.append(line)
            else:
                stdout_lines.append(line)

        begin_time = datetime.now()
        must_stop, output_finished = _start_stop_on_thread(process)

        heartbeat_thread(process, heartbeat)

        try:
            # Both streams share one queue, so a silent stream never delays the other one
            output_queue = queue.Queue()
            open_streams = 0
            for stream_name, stream in (
                ("stdout", process.stdout),
                ("stderr", process.stderr),
            ):
                # Streams are None when output isn't a pipe (file, file descriptor, null), hence there's nothing to read
                # This is also the case for stderr if we redirect it to stdout
                if stream is not None:
                    open_streams += 1
                    read_thread = threading.Thread(
                        target=_read_pipe, args=(stream, output_queue, stream_name)
                    )
                    read_thread.daemon = True  # thread dies with the program
                    read_thread.start()

            next_check = monotonic() + check_interval
            while open_streams:
                try:
                    stream_name, line = output_queue.get(
                        timeout=max(0, next_check - monotonic())
                    )
                except queue.Empty:
                    pass
                else:
                    if line is None:
                        open_streams -= 1
                    else:
                        __process_line(stream_name, line)

                # Don't run checks on every line, since this is slow with big outputs
                if monotonic() >= next_check:
                    __check_timeout(begin_time, timeout)
                    next_check = monotonic() + check_interval

            # Make sure we wait for the process to terminate, even after
            # output_queue has finished sending data, so we catch the exit code
            while process.poll() is None:
                try:
                    # Returns as soon as the process ends, without overloading CPU
                    process.wait(timeout=check_interval)
                except TimeoutExpired:
                    __check_timeout(begin_time, timeout)
            # Additional timeout check to make sure we don't return an exit code from processes
            # that were killed because of timeout
            __check_timeout(begin_time, timeout)
            exit_code = process.poll()
            output_stdout, output_stderr = __get_output()
            if split_streams:
                return exit_code, output_stdout, output_stderr
            return exit_code, output_stdout

        except KeyboardInterrupt:
            raise KbdInterruptGetOutput(_get_error_output(*__get_output()))
        finally:
            # Tell the thread to finish
            output_finished.set()

    def _monitor_process(
        process,  # type: Union[subprocess.Popen[str], subprocess.Popen]
        timeout,  # type: int
        encoding,  # type: str
        errors,  # type: str
    ):
        # type: (...) -> Union[Tuple[int, Optional[str]], Tuple[int, Optional[str], Optional[str]]]
        """
        Enforce timeout, and create a thread in order to enforce a stop_on condition
        Get stdout output and return it
        """

        begin_time = monotonic()
        must_stop, output_finished = _start_stop_on_thread(process)

        heartbeat_thread(process, heartbeat)

        if encoding is False:
            output_stdout = output_stderr = b""
        else:
            output_stdout = output_stderr = ""

        try:
            # Don't use process.wait() since it may deadlock on old Python versions
            # We need process.communicate() to have a timeout, since it only returns once every child which inherited
            # our output is finished. No output is lost when calling it again after a timeout.
            # Don't use check_interval here, since gathering partial output that often is slow with big outputs
            last_try = False
            while True:
                wait_time = 0.5
                if timeout and not must_stop["value"]:
                    time_left = begin_time + timeout - monotonic()
                    wait_time = max(0, min(wait_time, time_left))
                try:
                    output_stdout, output_stderr = process.communicate(
                        timeout=wait_time
                    )
                    break
                except TimeoutExpired as exc:
                    # Process has been killed, but something still keeps output open, let's return what we have so far
                    # Partial output is not available here on Windows and older Python versions
                    if last_try:
                        output_stdout = exc.output or output_stdout
                        output_stderr = exc.stderr
                        break
                    last_try = must_stop["killed"]
                # ValueError is raised on closed IO file
                except ValueError:
                    if process.poll() is not None:
                        break
                    sleep(check_interval)
                if (
                    timeout
                    and not must_stop["value"]
                    and monotonic() - begin_time >= timeout
                ):
                    # T stands for TIMEOUT REACHED
                    _stop_process(process, must_stop, "T")
            exit_code = process.poll()

            if split_streams:
                if stdout_destination is not None:
                    output_stdout = to_encoding(output_stdout, encoding, errors)
                if stderr_destination is not None:
                    output_stderr = to_encoding(output_stderr, encoding, errors)
            else:
                if stdout_destination is not None:
                    output_stdout = to_encoding(output_stdout, encoding, errors)

            _raise_if_stopped(
                process,
                timeout,
                must_stop,
                _get_error_output(output_stdout, output_stderr),
            )
            if split_streams:
                return exit_code, output_stdout, output_stderr
            return exit_code, output_stdout
        except KeyboardInterrupt:
            raise KbdInterruptGetOutput(_get_error_output(output_stdout, output_stderr))
        finally:
            # Tell the thread to finish
            output_finished.set()

    # After all the stuff above, here's finally the function main entry point
    output_stdout = output_stderr = None
    # What we log when it differs from what we return
    log_message = None
    # Process which needs to be stopped if anything goes wrong
    running_process = None

    try:
        # Don't launch anything if arguments are bogus
        if method not in ("monitor", "poller"):
            raise ValueError("Unknown method {} provided.".format(method))
        if io_priority:
            _validate_io_priority(io_priority)

        # Don't allow monitor method when stdout or stderr is callback/queue redirection (makes no sense)
        if method == "monitor" and (
            stdout_destination
            in [
                "callback",
                "queue",
            ]
            or stderr_destination in ["callback", "queue"]
        ):
            raise ValueError(
                'Cannot use callback or queue destination in monitor mode. Please use method="poller" argument.'
            )

        # Finally, we won't use encoding & errors arguments for Popen
        # since it would defeat the idea of binary pipe reading in live mode

        # Python >= 3.7 has creationflags arguments for process priority under windows
        # universal_newlines=True makes netstat command fail under windows
        # decoder may be cp437 or unicode_escape for dos commands or utf-8 for powershell

        if priority:
            process_prio = _validate_process_priority(priority)
            # Don't bother to make pylint go crazy on Windows missing os.nice()
            # pylint: disable=E1101
            if os_name == "nt" and sys.version_info >= (3, 7):
                creationflags |= process_prio

            # Actually we don't want preexec_fn since it's not thread safe, neither supported
            # in subinterpreters. We'll use set_priority() once the process is spawned
            # else:
            #     kwargs["preexec_fn"] = lambda: os.nice(process_prio)

        process = subprocess.Popen(
            command,
            stdin=stdin,
            stdout=_stdout,
            stderr=_stderr,
            shell=shell,
            universal_newlines=universal_newlines,
            encoding=encoding if encoding is not False else None,
            errors=errors if encoding is not False else None,
            creationflags=creationflags,
            bufsize=bufsize,  # 1 = line buffered
            close_fds=close_fds,
            **kwargs
        )
        running_process = process

        # Set process priority if not set earlier by creationflags
        if priority and (
            os_name != "nt" or (sys.version_info < (3, 7) and os_name == "nt")
        ):
            try:
                try:
                    set_priority(process.pid, priority)
                except psutil.AccessDenied as exc:
                    logger.warning(
                        "Cannot set process priority {}: {}. Access denied.".format(
                            priority, exc
                        )
                    )
                    logger.debug("Trace:", exc_info=True)
                except Exception as exc:
                    logger.warning(
                        "Cannot set process priority {}: {}".format(priority, exc)
                    )
                    logger.debug("Trace:", exc_info=True)
            except NameError:
                logger.warning(
                    "Cannot set process priority. No psutil module installed."
                )
                logger.debug("Trace:", exc_info=True)
        # Set io priority if given
        if io_priority:
            try:
                try:
                    set_io_priority(process.pid, io_priority)
                except psutil.AccessDenied as exc:
                    logger.warning(
                        "Cannot set io priority {}: {} Access denied.".format(
                            io_priority, exc
                        )
                    )
                    logger.debug("Trace:", exc_info=True)
                except Exception as exc:
                    logger.warning(
                        "Cannot set io priority {}: {}".format(io_priority, exc)
                    )
                    logger.debug("Trace:", exc_info=True)
                    raise
            except NameError:
                logger.warning("Cannot set io priority. No psutil module installed.")

        try:
            # let's return process information if callback was given
            if callable(process_callback):
                process_callback(process)
            if method == "poller" or live_output and _stdout is not False:
                if split_streams:
                    exit_code, output_stdout, output_stderr = _poll_process(
                        process, timeout, encoding, errors
                    )
                else:
                    exit_code, output_stdout = _poll_process(
                        process, timeout, encoding, errors
                    )
            else:
                if split_streams:
                    exit_code, output_stdout, output_stderr = _monitor_process(
                        process, timeout, encoding, errors
                    )
                else:
                    exit_code, output_stdout = _monitor_process(
                        process, timeout, encoding, errors
                    )
        except KbdInterruptGetOutput as exc:
            # We'll kill it right below
            running_process = None
            exit_code = -252
            output_stdout = "KeyboardInterrupted. Partial output\n{}".format(exc.output)
            # Process may already be finished
            _kill_process(process)
            if stdout_destination == "file" and output_stdout:
                _stdout.write(output_stdout.encode(encoding, errors=errors))
            if stderr_destination == "file" and output_stderr:
                _stderr.write(output_stderr.encode(encoding, errors=errors))
            elif stdout_destination == "file" and output_stderr:
                _stdout.write(output_stderr.encode(encoding, errors=errors))

        logger.debug(
            'Command "{}" returned with exit code "{}"'.format(log_command, exit_code)
        )
    except subprocess.CalledProcessError as exc:
        exit_code = exc.returncode
        try:
            output_stdout = exc.output
        except AttributeError:
            output_stdout = "command_runner: Could not obtain output from command."

        logger_fn = logger.error
        valid_exit_codes_msg = ""
        if valid_exit_codes:
            if valid_exit_codes is True or exit_code in valid_exit_codes:
                logger_fn = logger.info
                valid_exit_codes_msg = " allowed"

        if not silent:
            logger_fn(
                'Command "{}" failed with{} exit code "{}"'.format(
                    log_command,
                    valid_exit_codes_msg,
                    exc.returncode,
                )
            )
    except FileNotFoundError as exc:
        message = 'Command "{}" failed, file not found: {}'.format(
            log_command,
            to_encoding(_log_safe(exc.__str__()), error_encoding, errors),
        )
        if not silent:
            logger.error(message)
        if stdout_destination == "file":
            _stdout.write(message.encode(error_encoding, errors=errors))
        exit_code, output_stdout = (-253, message)
    except OSError as exc:
        message = 'Command "{}" failed because of OS: {}'.format(
            log_command,
            to_encoding(_log_safe(exc.__str__()), error_encoding, errors),
        )
        if not silent:
            logger.error(message)
        if stdout_destination == "file":
            _stdout.write(message.encode(error_encoding, errors=errors))
        exit_code, output_stdout = (-253, message)
    except TimeoutExpired as exc:
        # Has already been killed
        running_process = None
        output = to_encoding(exc.output, error_encoding, errors)
        message = 'Timeout {} seconds expired for command "{}" execution. Original output was: '.format(
            timeout, log_command
        )
        # Apply log_replace before truncating, or else we could log half of a string to replace
        log_message = message + _log_safe(output)[-1000:]
        message += output[-1000:]
        if not silent:
            logger.error(log_message)
        if stdout_destination == "file":
            _stdout.write(message.encode(error_encoding, errors=errors))
        exit_code, output_stdout = (-254, message)
    except StopOnInterrupt as exc:
        # Has already been killed
        running_process = None
        output = to_encoding(exc.output, error_encoding, errors)
        message = "Command {} was stopped because stop_on function returned True. Original output was: ".format(
            log_command
        )
        log_message = message + _log_safe(output)[-1000:]
        message += output[-1000:]
        if not silent:
            logger.info(log_message)
        if stdout_destination == "file":
            _stdout.write(message.encode(error_encoding, errors=errors))
        exit_code, output_stdout = (-251, message)
    except ValueError as exc:
        message = to_encoding(_log_safe(exc.__str__()), error_encoding, errors)
        if not silent:
            _log_error_with_trace(message)
        if stdout_destination == "file":
            _stdout.write(message)
        exit_code, output_stdout = (-250, message)
    # We need to be able to catch a broad exception
    # pylint: disable=W0703
    except Exception as exc:
        message = to_encoding(_log_safe(exc.__str__()), error_encoding, errors)
        if not silent:
            _log_error_with_trace(
                'Command "{}" failed for unknown reasons: {}'.format(
                    log_command, message
                )
            )
        exit_code, output_stdout = (-255, message)
    finally:
        # Never leave a process running behind, whatever happened
        if running_process is not None:
            _kill_process(running_process)
        if stdout_destination == "file":
            _stdout.close()
        if stderr_destination == "file":
            _stderr.close()

    # Make sure we send a simple queue end before leaving to make sure any queue read process will stop regardless
    # of command_runner state (useful when launching with queue and method poller which isn't supposed to write queues)
    if not no_close_queues:
        if stdout_destination == "queue":
            stdout.put(None)
        if stderr_destination == "queue":
            stderr.put(None)

    # With polling, we return None if nothing has been send to the queues
    # With monitor, process.communicate() will result in '' even if nothing has been sent
    # Let's fix this here
    if stdout_destination is None or (
        output_stdout is not None and len(output_stdout) == 0
    ):
        output_stdout = None
    if stderr_destination is None or (
        output_stderr is not None and len(output_stderr) == 0
    ):
        output_stderr = None

    stdout_output = to_encoding(output_stdout, error_encoding, errors)
    if stdout_output:
        logger.debug("STDOUT: " + (log_message or _log_safe(stdout_output)))
    if stderr_destination not in ["stdout", None]:
        stderr_output = _log_safe(to_encoding(output_stderr, error_encoding, errors))
        if stderr_output and not silent:
            if (
                exit_code == 0
                or valid_exit_codes is True
                or (valid_exit_codes and exit_code in valid_exit_codes)
            ):
                logger.debug("STDERR: " + stderr_output)
            else:
                logger.error("STDERR: " + stderr_output)

    if on_exit:
        logger.debug("Running on_exit callable.")
        on_exit()

    if split_streams:
        return exit_code, output_stdout, output_stderr
    return exit_code, _get_error_output(output_stdout, output_stderr)


@threaded
def command_runner_threaded(*args, **kwargs):
    """
    Threaded version of command_runner which returns concurrent.Future result
    """
    return command_runner(*args, **kwargs)


def deferred_command(command, defer_time=300):
    # type: (str, int) -> None
    """
    This is basically an ugly hack to launch commands which are detached from parent process
    Especially useful to launch an auto update/deletion of a running executable after a given amount of
    seconds after it finished
    """
    # Use ping as a standard timer in shell since it's present on virtually *any* system
    if os_name == "nt":
        deferrer = "ping 127.0.0.1 -n {} > NUL & ".format(defer_time)
    else:
        deferrer = "sleep {} && ".format(defer_time)

    # We'll create a independent shell process that will not be attached to any stdio interface
    # Our command shall be a single string since shell=True
    subprocess.Popen(
        deferrer + command,
        shell=True,
        stdin=None,
        stdout=None,
        stderr=None,
        close_fds=True,
    )
