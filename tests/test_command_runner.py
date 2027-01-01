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

__intname__ = "command_runner_tests"
__author__ = "Orsiris de Jong"
__copyright__ = "Copyright (C) 2015-2026 Orsiris de Jong"
__licence__ = "BSD 3 Clause"
__build__ = "2026122401"


import sys
import os
import platform
import re
import threading
import logging
import collections
from datetime import datetime
import subprocess
from time import sleep
import queue
import psutil


try:
    from command_runner import command_runner, command_runner_threaded, deferred_command
except ImportError:
    # In case we run tests without actually having installed command_runner
    sys.path.insert(0, os.path.abspath(os.path.join(__file__, os.pardir, os.pardir)))
    from command_runner import command_runner, command_runner_threaded, deferred_command


def timestamp(date):
    return date.timestamp()


# We need a logging unit here
logger = logging.getLogger()
logger.setLevel(logging.WARNING)
handler = logging.StreamHandler(sys.stdout)
handler.setLevel(logging.WARNING)
formatter = logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s")
handler.setFormatter(formatter)
logger.addHandler(handler)

streams = ["stdout", "stderr"]
methods = ["monitor", "poller"]

TEST_FILENAME = "README.md"
if os.name == "nt":
    ENCODING = "cp437"
    PING_CMD = "ping 127.0.0.1 -n 4"
    PING_CMD_10S = "ping 127.0.0.1 -n 10"
    PING_CMD_REDIR = PING_CMD + " 1>&2"
    # Make sure we run the failure command first so end result is okay
    PING_CMD_AND_FAILURE = "ping 0.0.0.0 -n 2 1>&2 & ping 127.0.0.1 -n 2"
    PING_FAILURE = "ping 0.0.0.0 -n 2 1>&2"

    PRINT_FILE_CMD = "type {}".format(TEST_FILENAME)
    # On widows, we cannot print binary files to console, type would transliterate it into text
    # This is a dummy test on windows
    PRINT_BINARY_FILE_CMD = "type C:\\Windows\\System32\\cmd.exe"
else:
    ENCODING = "utf-8"
    PING_CMD = ["ping", "-c", "4", "127.0.0.1"]
    PING_CMD_10S = ["ping", "-c", "10", "127.0.0.1"]
    PING_CMD_REDIR = "ping -c 4 127.0.0.1 1>&2"
    PING_CMD_AND_FAILURE = "ping -c 2 0.0.0.0 1>&2; ping -c 2 127.0.0.1"
    PRINT_FILE_CMD = "cat {}".format(TEST_FILENAME)
    PRINT_BINARY_FILE_CMD = "cat /bin/sh"
    PING_FAILURE = "ping -c 2 0.0.0.0 1>&2"


ELAPSED_TIME = timestamp(datetime.now())
PROCESS_ID = None
STREAM_OUTPUT = ""
PROC = None
ON_EXIT_CALLED = False


def reset_elapsed_time():
    global ELAPSED_TIME
    ELAPSED_TIME = timestamp(datetime.now())


def get_elapsed_time():
    return timestamp(datetime.now()) - ELAPSED_TIME


def running_on_github_actions():
    """
    This is set in github actions workflow with
          env:
        RUNNING_ON_GITHUB_ACTIONS: true
    """
    return os.environ.get("RUNNING_ON_GITHUB_ACTIONS") == "true"  # bash 'true'


def is_pypy():
    """
    Checks interpreter
    """
    return True if platform.python_implementation().lower() == "pypy" else False


def is_macos():
    """
    Checks if under Mac OS
    """
    return platform.system().lower() == "darwin"


def test_standard_ping_with_encoding():
    """
    Test command_runner with a standard ping and encoding parameter
    """
    for method in methods:
        print("method={}".format(method))
        exit_code, output = command_runner(PING_CMD, encoding=ENCODING, method=method)
        print(output)
        assert (
            exit_code == 0
        ), "Exit code should be 0 for ping command with method {}".format(method)


def test_standard_ping_with_default_encoding():
    """
    Without encoding, iter(stream.readline, '') will hang since the expected sentinel char would be b'':
    This could only happen on python <3.6 since command_runner decides to use an encoding anyway
    """
    for method in methods:
        exit_code, output = command_runner(PING_CMD, encoding=None, method=method)
        print(output)
        assert (
            exit_code == 0
        ), "Exit code should be 0 for ping command with method {}".format(method)


def test_standard_ping_with_encoding_disabled():
    """
    Without encoding disabled, we should have binary output
    """
    for method in methods:
        exit_code, output = command_runner(PING_CMD, encoding=False, method=method)
        print(output)
        assert (
            exit_code == 0
        ), "Exit code should be 0 for ping command with method {}".format(method)
        assert isinstance(output, bytes), "Output should be binary."


def test_direct_binary_output_to_stdout():
    """
    Without encoding disabled, we should have binary output
    """
    for method in methods:
        exit_code, output = command_runner(PRINT_BINARY_FILE_CMD, encoding=False, shell=True, method=method)
        print(output)
        assert (
            exit_code == 0
        ), "Exit code should be 0 for ping command with method {}".format(method)
        assert isinstance(output, bytes), "Output should be binary."

def test_timeout():
    """
    Test command_runner with a timeout
    """
    for method in methods:
        begin_time = datetime.now()
        exit_code, output = command_runner(PING_CMD, timeout=1, method=method)
        print(output)
        end_time = datetime.now()
        assert (
            end_time - begin_time
        ).total_seconds() < 2, "It took more than 2 seconds for a timeout=1 command to finish with method {}".format(
            method
        )
        assert (
            exit_code == -254
        ), "Exit code should be -254 on timeout with method {}".format(method)
        assert "Timeout" in output, "Output should have timeout with method {}".format(
            method
        )


def test_timeout_with_subtree_killing():
    """
    Launch a subtree of long commands and see if timeout actually kills them in time
    """
    if os.name != "nt":
        cmd = 'echo "test" && sleep 5 && echo "done"'
    else:
        cmd = "echo test && {} && echo done".format(PING_CMD)

    for method in methods:
        begin_time = datetime.now()
        exit_code, output = command_runner(cmd, shell=True, timeout=1, method=method)
        print(output)
        end_time = datetime.now()
        elapsed_time = (end_time - begin_time).total_seconds()
        assert (
            elapsed_time < 4
        ), "It took more than 2 seconds for a timeout=1 command to finish with method {}".format(
            method
        )
        assert (
            exit_code == -254
        ), "Exit code should be -254 on timeout with method {}".format(method)
        assert "Timeout" in output, "Output should have timeout with method {}".format(
            method
        )


def test_no_timeout():
    """
    Test with setting timeout=None
    """
    for method in methods:
        exit_code, output = command_runner(PING_CMD, timeout=None, method=method)
        print(output)
        assert (
            exit_code == 0
        ), "Without timeout, command should have run with method {}".format(method)


def test_live_output():
    """
    Test command_runner with live output to stdout
    """
    for method in methods:
        exit_code, _ = command_runner(
            PING_CMD, stdout=subprocess.PIPE, encoding=ENCODING, method=method
        )
        assert (
            exit_code == 0
        ), "Exit code should be 0 for ping command with method {}".format(method)


def test_not_found():
    """
    Test command_runner with an unexisting command
    """
    for method in methods:
        print("The following command should fail with method {}".format(method))
        exit_code, output = command_runner("unknown_command_nowhere_to_be_found_1234")
        assert (
            exit_code == -253
        ), "Unknown command should trigger a -253 exit code with method {}".format(
            method
        )
        assert "failed" in output, "Error code -253 should be Command x failed, reason"


def test_file_output():
    """
    Test command_runner with file output instead of stdout
    """
    for method in methods:
        stdout_filename = "temp.test"
        stderr_filename = "temp.test.err"
        print("The following command should timeout")
        exit_code, output = command_runner(
            PING_CMD,
            timeout=1,
            stdout=stdout_filename,
            stderr=stderr_filename,
            method=method,
        )
        assert os.path.isfile(
            stdout_filename
        ), "Log file does not exist with method {}".format(method)

        with open(stdout_filename, "r", encoding=ENCODING) as file_handle:
            output = file_handle.read()

        assert os.path.isfile(
            stderr_filename
        ), "stderr log file does not exist with method {}".format(method)
        assert (
            exit_code == -254
        ), "Exit code should be -254 for timeouts with method {}".format(method)
        assert "Timeout" in output, "Output should have timeout with method {}".format(
            method
        )

        # arbitrary time to make sure file handle was closed
        sleep(3)
        os.remove(stdout_filename)
        os.remove(stderr_filename)


def test_file_output_returns_when_command_ends():
    """
    When output isn't a pipe, command_runner must return once the command is done instead of waiting for timeout
    """
    stdout_filename = "temp_returns.test"
    stderr_filename = "temp_returns.test.err"
    command = [
        sys.executable,
        "-c",
        "import sys; print('out'); sys.stderr.write('err')",
    ]

    def read_and_remove(filename):
        with open(filename, "r", encoding=ENCODING) as file_handle:
            content = file_handle.read()
        os.remove(filename)
        return content

    for arguments in [
        {"method": "monitor"},
        {"method": "poller"},
        {"live_output": True},
    ]:
        # stdout only, stderr is redirected to stdout
        exit_code, output = command_runner(
            command, stdout=stdout_filename, timeout=5, **arguments
        )
        content = read_and_remove(stdout_filename)
        assert exit_code == 0, "arguments={}, output={}".format(arguments, output)
        assert output is None, "arguments={}".format(arguments)
        assert "out" in content and "err" in content, content
        assert "Timeout" not in content, content

        # stderr only
        exit_code, output = command_runner(
            command, stderr=stderr_filename, timeout=5, **arguments
        )
        content = read_and_remove(stderr_filename)
        assert exit_code == 0, "arguments={}, output={}".format(arguments, output)
        assert output == "out\n", "arguments={}".format(arguments)
        assert content == "err", content

        # Both files
        exit_code, stdout, stderr = command_runner(
            command,
            stdout=stdout_filename,
            stderr=stderr_filename,
            split_streams=True,
            timeout=5,
            **arguments
        )
        content = read_and_remove(stdout_filename)
        err_content = read_and_remove(stderr_filename)
        assert exit_code == 0, "arguments={}, output={}".format(arguments, stdout)
        assert stdout is None and stderr is None, "arguments={}".format(arguments)
        assert content.strip() == "out", content
        assert err_content == "err", err_content

        # Already opened file
        with open(stdout_filename, "wb") as file_handle:
            exit_code, output = command_runner(
                command, stdout=file_handle, timeout=5, **arguments
            )
        content = read_and_remove(stdout_filename)
        assert exit_code == 0, "arguments={}, output={}".format(arguments, output)
        assert "out" in content and "err" in content, content


def test_log_replace():
    """
    Strings from log_replace must never be logged, and the command must never show up unmodified in messages
    """

    class LogCapture(logging.Handler):
        def __init__(self):
            logging.Handler.__init__(self)
            self.contents = ""

        def emit(self, record):
            self.contents += self.format(record) + "\n"

    def run(command, **arguments):
        log_capture = LogCapture()
        runner_logger = logging.getLogger("command_runner")
        previous_level = runner_logger.level
        runner_logger.setLevel(logging.DEBUG)
        runner_logger.addHandler(log_capture)
        try:
            return command_runner(command, **arguments), log_capture.contents
        finally:
            runner_logger.removeHandler(log_capture)
            runner_logger.setLevel(previous_level)

    def raise_error(line):
        raise RuntimeError("Cannot handle " + line)

    def python_cmd(code):
        return [sys.executable, "-c", code, "mypassword"]

    log_replace = {"mypassword": "****"}
    print_code = "import sys; print(sys.argv[1]); sys.stderr.write(sys.argv[1])"
    sleep_code = "import time; time.sleep(10)"
    print_sleep_code = (
        "import sys, time; print(sys.argv[1], flush=True); time.sleep(10)"
    )

    # Whenever the command does not print anything, messages must not contain the replaced string either
    for name, command, arguments, expected_exit_code in [
        ("success", python_cmd("pass"), {}, 0),
        ("failure", python_cmd("import sys; sys.exit(3)"), {}, 3),
        ("timeout", python_cmd(sleep_code), {"timeout": 1}, -254),
        ("stop_on", python_cmd(sleep_code), {"stop_on": lambda: True}, -251),
        ("not found", ["nonexistent_command", "mypassword"], {}, -253),
        ("name not found", ["nonexistent_mypassword"], {}, -253),
        ("bogus method", python_cmd("pass"), {"method": "bogus"}, -250),
        (
            "failing callback",
            python_cmd(print_code),
            {"method": "poller", "stdout": raise_error},
            -255,
        ),
    ]:
        (exit_code, output), logs = run(command, log_replace=log_replace, **arguments)
        msg = "case={}, output={}, logs={}".format(name, output, logs)
        assert exit_code == expected_exit_code, msg
        assert "mypassword" not in logs, msg
        assert "mypassword" not in (output or ""), msg

    # When the command prints the string, it's replaced in logs but the output is left untouched
    for method in methods:
        (exit_code, stdout, stderr), logs = run(
            python_cmd(print_code),
            log_replace=log_replace,
            split_streams=True,
            method=method,
        )
        assert (exit_code, stdout, stderr) == (0, "mypassword\n", "mypassword")
        assert "mypassword" not in logs, logs
        assert "STDOUT: ****" in logs and "STDERR: ****" in logs, logs

        (exit_code, output), logs = run(
            python_cmd(print_sleep_code),
            log_replace=log_replace,
            timeout=2,
            method=method,
        )
        assert exit_code == -254
        assert output.endswith("Original output was: mypassword\n"), output
        assert output.count("mypassword") == 1, output
        assert "mypassword" not in logs, logs

    # Truncated output must not contain parts of the string
    (exit_code, output), logs = run(
        python_cmd(
            "import time; print('mypass' + 'word' + 'x' * 995, flush=True); time.sleep(10)"
        ),
        log_replace=log_replace,
        timeout=2,
    )
    assert exit_code == -254
    assert "wordx" not in logs and "x" * 995 in logs, logs

    # Strings containing each other, and replacement that isn't a string
    (exit_code, _), logs = run(
        python_cmd("pass") + ["abc", "abcdef", "ghi"],
        log_replace={"abc": "short", "abcdef": "long", "ghi": None},
    )
    assert exit_code == 0
    assert "'short', 'long', 'None'" in logs, logs


def test_valid_exit_codes():
    """
    Test command_runner with a failed ping but that should not trigger an error

    # WIP We could improve tests here by capturing logs
    """
    valid_exit_codes = [0, 1, 2]
    if is_macos():
        valid_exit_codes.append(68)  # ping non-existent exits with such on Mac
    for method in methods:

        exit_code, _ = command_runner(
            "ping nonexistent_host",
            shell=True,
            valid_exit_codes=valid_exit_codes,
            method=method,
        )
        assert (
            exit_code in valid_exit_codes
        ), "Exit code not in valid list with method {}".format(method)

        exit_code, _ = command_runner(
            "ping nonexistent_host", shell=True, valid_exit_codes=True, method=method
        )
        assert exit_code != 0, "Exit code should not be equal to 0"

        exit_code, _ = command_runner(
            "ping nonexistent_host", shell=True, valid_exit_codes=False, method=method
        )
        assert exit_code != 0, "Exit code should not be equal to 0"

        exit_code, _ = command_runner(
            "ping nonexistent_host", shell=True, valid_exit_codes=None, method=method
        )
        assert exit_code != 0, "Exit code should not be equal to 0"


def test_unix_only_split_command():
    """
    This test is specifically written when command_runner receives a str command instead of a list on unix
    """
    if os.name == "posix":
        for method in methods:
            exit_code, _ = command_runner(" ".join(PING_CMD), method=method)
            assert (
                exit_code == 0
            ), "Non split command should not trigger an error with method {}".format(
                method
            )


def test_create_no_window():
    """
    Only used on windows, when we don't want to create a cmd visible windows
    """
    for method in methods:
        exit_code, _ = command_runner(PING_CMD, windows_no_window=True, method=method)
        assert exit_code == 0, "Should have worked too with method {}".format(method)


def test_read_file():
    """
    Read a couple of times the same file to be sure we don't get garbage from _read_pipe()
    This is a random failure detection test
    """

    with open(TEST_FILENAME, "r", encoding=ENCODING) as file:
        file_content = file.read()
    for method in methods:
        # pypy is quite slow with poller method on github actions.
        # Lets lower rounds
        max_rounds = 100 if is_pypy() else 1000
        print("\nSetting up test_read_file for {} rounds".format(max_rounds))
        for round in range(0, max_rounds):
            print("Comparison round {} with method {}".format(round, method))
            exit_code, output = command_runner(
                PRINT_FILE_CMD, shell=True, method=method
            )
            if os.name == "nt":
                output = output.replace("\r\n", "\n")

            assert (
                exit_code == 0
            ), "Did not succeed to read {}, method={}, exit_code: {}, output: {}".format(
                TEST_FILENAME, method, exit_code, output
            )
            assert (
                file_content == output
            ), "Round {} File content and output are not identical, method={}".format(
                round, method
            )


def test_stop_on_argument():
    expected_output_regex = "Command .* was stopped because stop_on function returned True. Original output was:"

    def stop_on():
        """
        Simple function that returns True two seconds after reset_elapsed_time() has been called
        """
        if get_elapsed_time() > 2:
            return True

    for method in methods:
        reset_elapsed_time()
        print("method={}".format(method))
        exit_code, output = command_runner(PING_CMD, stop_on=stop_on, method=method)

        assert (
            exit_code == -251
        ), "Monitor mode should have been stopped by stop_on with exit_code -251. method={}, exit_code: {}, output: {}".format(
            method, exit_code, output
        )
        assert (
            re.match(expected_output_regex, output, re.MULTILINE) is not None
        ), "stop_on output is bogus. method={}, exit_code: {}, output: {}".format(
            method, exit_code, output
        )


def remove_file(filename):
    """
    On Windows, a killed process may keep its files open for a short time, during which they cannot be deleted
    """
    for _ in range(50):
        try:
            os.remove(filename)
            return
        except PermissionError:
            sleep(0.1)
    os.remove(filename)


def test_stop_on_respects_check_interval():
    """
    When there's no output to read, poller must wait check_interval between two checks instead of overloading CPU
    """
    command = [sys.executable, "-c", "import time; time.sleep(2)"]
    long_command = [sys.executable, "-c", "import time; time.sleep(20)"]
    filename = "temp_check_interval.test"

    for stdout in [False, filename]:
        calls = []
        exit_code, output = command_runner(
            command,
            method="poller",
            stdout=stdout,
            check_interval=0.1,
            stop_on=lambda: calls.append(True),
        )
        if stdout:
            remove_file(stdout)
        assert exit_code == 0, "stdout={}, output={}".format(stdout, output)
        # We expect about 20 calls, but let's not be picky on slow machines
        assert (
            5 <= len(calls) <= 50
        ), "stop_on should be called every check_interval, got {} calls with stdout={}".format(
            len(calls), stdout
        )

        # stop_on and timeout must still work without output to read
        for arguments, expected_exit_code in [
            ({"stop_on": lambda: True}, -251),
            ({"timeout": 1}, -254),
        ]:
            reset_elapsed_time()
            exit_code, output = command_runner(
                long_command, method="poller", stdout=stdout, **arguments
            )
            elapsed_time = get_elapsed_time()
            if stdout:
                remove_file(stdout)
            assert (
                exit_code == expected_exit_code
            ), "stdout={}, exit_code={}, output={}".format(stdout, exit_code, output)
            assert elapsed_time < 10, "Process should have been stopped earlier"


def test_poller_silent_stream():
    """
    When only one of stdout / stderr has output, it must not be delayed by the other one
    """
    lines = 400

    def interrupt():
        raise KeyboardInterrupt

    for stream in ["stdout", "stderr"]:
        command = [
            sys.executable,
            "-c",
            "import sys, time\nfor i in range({}): print('line', i, file=sys.{})\nsys.{}.flush()\ntime.sleep(30)".format(
                lines, stream, stream
            ),
        ]
        received = []

        def got_all_lines():
            return len(received) == lines

        # Interrupted commands must return everything received so far
        for arguments, expected_exit_code in [
            ({"timeout": 5}, -254),
            ({"timeout": 20, "stop_on": got_all_lines}, -251),
            (
                {"timeout": 20, "stop_on": lambda: got_all_lines() and interrupt()},
                -252,
            ),
        ]:
            received.clear()
            arguments[stream] = received.append
            reset_elapsed_time()
            exit_code, stdout, _ = command_runner(
                command, method="poller", split_streams=True, **arguments
            )
            elapsed_time = get_elapsed_time()
            msg = "stream={}, exit_code={}, received={}, output={}".format(
                stream, exit_code, len(received), stdout
            )
            assert exit_code == expected_exit_code, msg
            assert len(received) == lines, msg
            assert stdout.rstrip().endswith("line {}".format(lines - 1)), msg
            assert elapsed_time < 15, msg


def test_poller_big_output():
    """
    Big outputs must be complete and quick to get, and stop_on must not be called on every line
    """
    lines = 80000
    calls = []
    reset_elapsed_time()
    exit_code, output = command_runner(
        [
            sys.executable,
            "-c",
            "for i in range({}): print(str(i).zfill(100))".format(lines),
        ],
        method="poller",
        timeout=60,
        check_interval=0.1,
        stop_on=lambda: calls.append(True),
    )
    elapsed_time = get_elapsed_time()
    assert exit_code == 0, output[-200:]
    assert output.splitlines() == [str(i).zfill(100) for i in range(lines)]
    assert len(calls) <= elapsed_time / 0.1 + 2, "stop_on called {} times".format(
        len(calls)
    )
    assert elapsed_time < 15, "Took {} seconds".format(elapsed_time)

    # Continuous output must not prevent timeout
    reset_elapsed_time()
    exit_code, _ = command_runner(
        [sys.executable, "-c", "while True: print('x' * 100)"],
        method="poller",
        timeout=1,
    )
    assert exit_code == -254
    assert get_elapsed_time() < 15


def test_poller_stop_on_after_exit():
    """
    stop_on becoming True once the process is finished must not be reported as OS error
    """
    processes = []
    exit_code, output = command_runner(
        [sys.executable, "-c", "print('done')"],
        method="poller",
        process_callback=processes.append,
        stop_on=lambda: processes[0].poll() is not None,
    )
    # Depends on whether stop_on answers before or after we noticed that the process is finished
    assert exit_code in (0, -251), output
    assert output.rstrip().endswith("done"), output


def test_poller_binary_live_output():
    """
    Binary live output must work for stderr too
    """
    exit_code, stdout, stderr = command_runner(
        [
            sys.executable,
            "-c",
            "import sys; sys.stdout.write('out'); sys.stderr.write('err')",
        ],
        live_output=True,
        encoding=False,
        split_streams=True,
    )
    assert (exit_code, stdout, stderr) == (0, b"out", b"err")


def test_no_process_left_running():
    """
    When something goes wrong after launch, the process must be stopped and we must return right away
    """
    command = [
        sys.executable,
        "-c",
        "import sys, time; print('out', flush=True); sys.stderr.write('err\\n'); sys.stderr.flush(); time.sleep(20)",
    ]

    def assert_process_ends(process, msg):
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            assert False, "Process has been left running, {}".format(msg)

    def raise_error(*_):
        raise RuntimeError("user function failed")

    def exit_program(*_):
        sys.exit(5)

    class ClosedConsole:
        def write(self, _):
            raise BrokenPipeError("console is closed")

    for arguments, expected_exit_code in [
        ({"method": "poller", "stdout": raise_error}, -255),
        ({"method": "poller", "stderr": raise_error}, -255),
        ({"method": "poller", "stop_on": raise_error}, -255),
        ({"method": "monitor", "stop_on": raise_error}, -255),
        ({"live_output": True}, -253),
    ]:
        processes = []
        console = sys.stdout
        if arguments.get("live_output"):
            sys.stdout = ClosedConsole()
        reset_elapsed_time()
        try:
            exit_code, output = command_runner(
                command, process_callback=processes.append, **arguments
            )
        finally:
            sys.stdout = console
        elapsed_time = get_elapsed_time()
        msg = "arguments={}, exit_code={}, output={}".format(
            arguments, exit_code, output
        )
        assert_process_ends(processes[0], msg)
        assert elapsed_time < 10, msg
        assert exit_code == expected_exit_code, msg

    # process_callback itself fails
    processes = []

    def failing_process_callback(process):
        processes.append(process)
        raise_error()

    exit_code, output = command_runner(
        command, process_callback=failing_process_callback
    )
    assert_process_ends(processes[0], "failing process_callback")
    assert exit_code == -255, output

    # Program exit requests must go through, but still stop the process
    for arguments in [
        {"method": "poller", "stdout": exit_program},
        {"method": "poller", "stop_on": exit_program},
        {"method": "monitor", "stop_on": exit_program},
    ]:
        processes = []
        try:
            command_runner(command, process_callback=processes.append, **arguments)
        except SystemExit as exc:
            assert exc.code == 5
        else:
            assert False, "SystemExit should not be caught, {}".format(arguments)
        finally:
            assert_process_ends(processes[0], arguments)


def test_process_ends_while_killing_it():
    """
    psutil raises NoSuchProcess when the process finishes while we're looking for its childs
    This must not prevent us from returning the right exit code
    """

    def no_such_process(self, *_, **__):
        raise psutil.NoSuchProcess(self.pid)

    def raise_error(_):
        raise RuntimeError("user function failed")

    command = [
        sys.executable,
        "-c",
        "import time; print('out', flush=True); time.sleep(8)",
    ]
    original_children = psutil.Process.children
    psutil.Process.children = no_such_process
    try:
        for arguments, expected_exit_code in [
            ({"method": "monitor", "timeout": 1}, -254),
            ({"method": "poller", "timeout": 1}, -254),
            ({"method": "monitor", "stop_on": lambda: True}, -251),
            ({"method": "poller", "stop_on": lambda: True}, -251),
            ({"method": "poller", "stdout": raise_error}, -255),
        ]:
            exit_code, output = command_runner(command, **arguments)
            assert exit_code == expected_exit_code, "arguments={}, output={}".format(
                arguments, output
            )
    finally:
        psutil.Process.children = original_children


def test_background_child_keeps_output_open():
    """
    timeout and stop_on must work when a background child still keeps our output open after its parent is finished
    """
    pid_file = "temp_background_child.test"
    # Output needs to be given explicitly, or else it's not inherited on Windows
    start_child = (
        "import subprocess, sys; print('out', flush=True); "
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(40)'], "
        "stdout=sys.stdout, stderr=sys.stderr); "
        "open('{}', 'w').write(str(child.pid))".format(pid_file)
    )
    # Same as above, but the command itself keeps running
    start_child_and_wait = (
        "import subprocess, sys, time; "
        "subprocess.call([sys.executable, '-c', sys.argv[1]], stdout=sys.stdout, stderr=sys.stderr); "
        "time.sleep(40)"
    )

    def child_started():
        return os.path.isfile(pid_file) and os.path.getsize(pid_file) > 0

    for method in methods:
        for command, arguments, expected_exit_code in [
            ([start_child], {"timeout": 5}, -254),
            ([start_child_and_wait, start_child], {"timeout": 5}, -254),
            ([start_child], {"timeout": 30, "stop_on": child_started}, -251),
        ]:
            reset_elapsed_time()
            exit_code, output = command_runner(
                [sys.executable, "-c"] + command, method=method, **arguments
            )
            elapsed_time = get_elapsed_time()
            msg = "method={}, arguments={}, exit_code={}, output={}".format(
                method, arguments, exit_code, output
            )
            try:
                assert child_started(), msg
                with open(pid_file, encoding="utf-8") as file_handle:
                    psutil.Process(int(file_handle.read())).kill()
            except psutil.NoSuchProcess:
                pass
            finally:
                if os.path.isfile(pid_file):
                    remove_file(pid_file)

            assert exit_code == expected_exit_code, msg
            assert elapsed_time < 20, msg
            # monitor method cannot get partial output on Windows and older Python versions in that case
            if method == "poller" or (os.name != "nt" and sys.version_info >= (3, 8)):
                assert output.rstrip().endswith("out"), msg


def test_slow_stop_on():
    """
    A slow or stuck stop_on must not prevent timeout from working, nor block once the command is finished
    It must still be honored when it answers while the command runs
    """
    for method in methods:
        for command_duration, stop_on_duration, stop_on_result, timeout, expected in [
            (0, 20, True, None, 0),
            (0, 20, RuntimeError("Slow failure"), None, 0),
            (30, 20, True, 2, -254),
            (30, 2, True, None, -251),
            (30, 2, True, 20, -251),
            (30, 2, RuntimeError("Slow failure"), 20, -255),
            (30, 2, KeyboardInterrupt(), 20, -252),
        ]:
            release = threading.Event()

            def slow_stop_on():
                release.wait(stop_on_duration)
                if isinstance(stop_on_result, BaseException):
                    raise stop_on_result
                return stop_on_result

            reset_elapsed_time()
            exit_code, output = command_runner(
                [
                    sys.executable,
                    "-c",
                    "import time; print('out', flush=True); time.sleep({})".format(
                        command_duration
                    ),
                ],
                method=method,
                stop_on=slow_stop_on,
                timeout=timeout,
            )
            elapsed_time = get_elapsed_time()
            release.set()
            msg = "method={}, command={}s, stop_on={}s {}, timeout={}: exit_code={}, elapsed={}, output={}".format(
                method,
                command_duration,
                stop_on_duration,
                stop_on_result,
                timeout,
                exit_code,
                elapsed_time,
                output,
            )
            assert exit_code == expected, msg
            assert elapsed_time < 15, msg


def test_bogus_arguments_do_not_launch_command():
    """
    Invalid arguments must be refused before launching anything
    """
    for arguments in [
        {"method": "bogus"},
        {"method": "bogus", "live_output": True},
        {"io_priority": "bogus"},
        {"priority": "bogus"},
    ]:
        processes = []
        exit_code, output = command_runner(
            [sys.executable, "-c", "pass"],
            process_callback=processes.append,
            **arguments
        )
        assert exit_code == -250, "arguments={}, output={}".format(arguments, output)
        assert not processes, "Command was launched with {}".format(arguments)


def test_process_callback():
    def callback(process_id):
        global PROCESS_ID
        PROCESS_ID = process_id

    for method in methods:
        exit_code, output = command_runner(
            PING_CMD, method=method, process_callback=callback
        )
        assert (
            exit_code == 0
        ), "Wrong exit code. method={}, exit_code: {}, output: {}".format(
            method, exit_code, output
        )
        assert isinstance(
            PROCESS_ID, subprocess.Popen
        ), 'callback did not work properly. PROCESS_ID="{}"'.format(PROCESS_ID)


def test_stream_callback():
    global STREAM_OUTPUT

    def stream_callback(string):
        global STREAM_OUTPUT
        STREAM_OUTPUT += string
        print("CALLBACK: ", string)

    for stream in streams:
        stream_args = {stream: stream_callback}
        for method in methods:
            STREAM_OUTPUT = ""
            try:
                print("Method={}, stream={}, output=callback".format(method, stream))
                exit_code, output = command_runner(
                    PING_CMD_REDIR, shell=True, method=method, **stream_args
                )
            except ValueError:
                if method == "poller":
                    assert False, "ValueError should not be produced in poller mode."
            if method == "poller":
                assert (
                    exit_code == 0
                ), "Wrong exit code. method={}, exit_code: {}, output: {}".format(
                    method, exit_code, output
                )

                # Since we redirect STDOUT to STDERR
                assert (
                    STREAM_OUTPUT == output
                ), "Callback stream should contain same result as output"
            else:
                assert (
                    exit_code == -250
                ), "stream_callback exit_code is bogus. method={}, exit_code: {}, output: {}".format(
                    method, exit_code, output
                )


def test_queue_output():
    """
    Thread command runner and get it's output queue
    """

    # pypy is quite slow with poller method on github actions.
    # Lets lower rounds
    max_rounds = 100 if is_pypy() else 1000
    print("\nSetting up test_read_file for {} rounds".format(max_rounds))
    for i in range(0, max_rounds):
        for stream in streams:
            for method in methods:
                if method == "monitor" and i > 1:
                    # Dont bother to repeat the test for monitor mode more than once
                    continue
                output_queue = queue.Queue()
                stream_output = ""
                stream_args = {stream: output_queue}
                print(
                    "Round={}, Method={}, stream={}, output=queue".format(
                        i, method, stream
                    )
                )
                thread_result = command_runner_threaded(
                    PRINT_FILE_CMD, shell=True, method=method, **stream_args
                )

                read_queue = True
                while read_queue:
                    try:
                        line = output_queue.get(timeout=0.1)
                    except queue.Empty:
                        pass
                    else:
                        if line is None:
                            break
                        else:
                            stream_output += line

                exit_code, output = thread_result.result()

                if method == "poller":
                    assert (
                        exit_code == 0
                    ), "Wrong exit code. method={}, exit_code: {}, output: {}".format(
                        method, exit_code, output
                    )
                    # Since we redirect STDOUT to STDERR
                    if stream == "stdout":
                        assert (
                            stream_output == output
                        ), "stdout queue output should contain same result as output"
                    if stream == "stderr":
                        assert (
                            len(stream_output) == 0
                        ), "stderr queue output should be empty"
                else:
                    assert (
                        exit_code == -250
                    ), "stream_queue exit_code is bogus. method={}, exit_code: {}, output: {}".format(
                        method, exit_code, output
                    )


def test_queue_non_threaded_command_runner():
    """
    Test queue output when the caller handles its own reader thread instead of using command_runner_threaded
    """

    def read_queue(output_queue, stream_output):
        """
        Read the queue as thread
        Our problem here is that the thread can live forever if we don't check a global value, which is...well ugly
        """
        read_queue = True
        while read_queue:
            try:
                line = output_queue.get(timeout=1)
            except queue.Empty:
                pass
            else:
                # The queue reading can be stopped once 'None' is received.
                if line is None:
                    read_queue = False
                else:
                    stream_output["value"] += line
                    # ADD YOUR LIVE CODE HERE
        return stream_output

    for i in range(0, 20):
        for cmd in [PING_CMD, PRINT_FILE_CMD]:
            if cmd == PRINT_FILE_CMD:
                shell_args = {"shell": True}
            else:
                shell_args = {"shell": False}
            # Create a new queue that command_runner will fill up
            output_queue = queue.Queue()
            stream_output = {"value": ""}
            # Create a thread of read_queue() in order to read the queue while command_runner executes the command
            read_thread = threading.Thread(
                target=read_queue, args=(output_queue, stream_output)
            )
            read_thread.daemon = True  # thread dies with the program
            read_thread.start()

            # Launch command_runner
            print("Round={}, cmd={}".format(i, cmd))
            exit_code, output = command_runner(
                cmd, stdout=output_queue, method="poller", **shell_args
            )
            assert (
                exit_code == 0
            ), "PING_CMD Exit code is not okay. exit_code={}, output={}".format(
                exit_code, output
            )

            # Wait until we are sure that we emptied the queue
            while not output_queue.empty():
                sleep(0.1)

            assert stream_output["value"] == output, "Output should be identical"


def test_double_queue_threaded_stop():
    """
    Use both stdout and stderr queues and make them stop
    """

    stdout_queue = queue.Queue()
    stderr_queue = queue.Queue()
    thread_result = command_runner_threaded(
        PING_CMD_AND_FAILURE,
        method="poller",
        shell=True,
        stdout=stdout_queue,
        stderr=stderr_queue,
    )

    print("Begin to read queues")
    read_stdout = read_stderr = True
    while read_stdout or read_stderr:
        try:
            stdout_line = stdout_queue.get(timeout=0.1)
        except queue.Empty:
            pass
        else:
            if stdout_line is None:
                read_stdout = False
                print("stdout is finished")
            else:
                print("STDOUT:", stdout_line)

        try:
            stderr_line = stderr_queue.get(timeout=0.1)
        except queue.Empty:
            pass
        else:
            if stderr_line is None:
                read_stderr = False
                print("stderr is finished")
            else:
                print("STDERR:", stderr_line)

    while True:
        done = thread_result.done()
        print("Thread is done:", done)
        if done:
            break
        sleep(1)

    exit_code, _ = thread_result.result()
    assert exit_code == 0, "We did not succeed in running the thread"


def test_deferred_command():
    """
    Using deferred_command in order to run a command after a given timespan
    """
    test_filename = "deferred_test_file"
    if os.path.isfile(test_filename):
        os.remove(test_filename)
    deferred_command("echo test > {}".format(test_filename), defer_time=5)
    assert os.path.isfile(test_filename) is False, "File should not exist yet"
    sleep(6)
    assert os.path.isfile(test_filename) is True, "File should exist now"
    os.remove(test_filename)


def test_powershell_output():
    # Don't bother to test powershell on other platforms than windows
    if os.name != "nt":
        return
    """
    Parts from windows_tools.powershell are used here
    """

    powershell_interpreter = None
    # Try to guess powershell path if no valid path given
    interpreter_executable = "powershell.exe"
    for syspath in ["sysnative", "system32"]:
        try:
            # Let's try native powershell (64 bit) first or else
            # Import-Module may fail when running 32 bit powershell on 64 bit arch
            best_guess = os.path.join(
                os.environ.get("SYSTEMROOT", "C:"),
                syspath,
                "WindowsPowerShell",
                "v1.0",
                interpreter_executable,
            )
            if os.path.isfile(best_guess):
                powershell_interpreter = best_guess
                break
        except KeyError:
            pass
    if powershell_interpreter is None:
        try:
            ps_paths = os.path.dirname(os.environ["PSModulePath"]).split(";")
            for ps_path in ps_paths:
                if ps_path.endswith("Modules"):
                    ps_path = ps_path.strip("Modules")
                possible_ps_path = os.path.join(ps_path, interpreter_executable)
                if os.path.isfile(possible_ps_path):
                    powershell_interpreter = possible_ps_path
                    break
        except KeyError:
            pass

    if powershell_interpreter is None:
        raise OSError("Could not find any valid powershell interpreter")

    # Do not add -NoProfile so we don't end up in a path we're not supposed to
    command = powershell_interpreter + " -NonInteractive -NoLogo %s" % PING_CMD
    exit_code, output = command_runner(command, encoding="unicode_escape")
    print("powershell: ", exit_code, output)
    assert exit_code == 0, "Powershell execution failed."


def test_null_redir():
    for method in methods:
        print("method={}".format(method))
        exit_code, output = command_runner(PING_CMD, stdout=False)
        print(exit_code)
        print("OUTPUT:", output)
        assert output is None, "We should not have any output here"

        exit_code, output = command_runner(
            PING_CMD_AND_FAILURE, shell=True, stderr=False
        )
        print(exit_code)
        print("OUTPUT:", output)
        assert "0.0.0.0" not in output, "We should not get error output from here"

    for method in methods:
        print("method={}".format(method))
        exit_code, stdout, stderr = command_runner(
            PING_CMD, split_streams=True, stdout=False, stderr=False
        )
        print(exit_code)
        print("STDOUT:", stdout)
        print("STDERR:", stderr)
        assert stdout is None, "We should not have any output from stdout"
        assert stderr is None, "We should not have any output from stderr"

        exit_code, stdout, stderr = command_runner(
            PING_CMD_AND_FAILURE,
            shell=True,
            split_streams=True,
            stdout=False,
            stderr=False,
        )
        print(exit_code)
        print("STDOUT:", stdout)
        print("STDERR:", stderr)
        assert stdout is None, "We should not have any output from stdout"
        assert stderr is None, "We should not have any output from stderr"


def test_split_streams():
    """
    Test replacing output with stdout and stderr output
    """
    for cmd in [PING_CMD, PING_CMD_AND_FAILURE]:
        for method in methods:
            print("cmd={}, method={}".format(cmd, method))

            try:
                exit_code, _ = command_runner(
                    cmd, method=method, shell=True, split_streams=True
                )
            except ValueError:
                # Should generate a valueError
                pass
            except Exception as exc:
                assert (
                    False
                ), "We should have too many values to unpack here: {}".format(exc)

            exit_code, stdout, stderr = command_runner(
                cmd, method=method, shell=True, split_streams=True
            )
            print("exit_code:", exit_code)
            print("STDOUT:", stdout)
            print("STDERR:", stderr)
            if cmd == PING_CMD:
                assert (
                    exit_code == 0
                ), "Exit code should be 0 for ping command with method {}".format(
                    method
                )
                assert "127.0.0.1" in stdout
                assert stderr is None
            if cmd == PING_CMD_AND_FAILURE:
                assert (
                    exit_code == 0
                ), "Exit code should be 0 for ping command with method {}".format(
                    method
                )
                assert "127.0.0.1" in stdout
                assert "0.0.0.0" in stderr


def test_split_streams_with_failing_command():
    """
    A failing command that writes to stderr must return its result regardless of valid_exit_codes
    """
    command = [
        sys.executable,
        "-c",
        "import sys; print('out'); sys.stderr.write('err'); sys.exit(3)",
    ]
    for method in methods:
        for valid_exit_codes in [False, None, True, [3], [0, 1]]:
            on_exit_calls = []
            exit_code, stdout, stderr = command_runner(
                command,
                split_streams=True,
                method=method,
                valid_exit_codes=valid_exit_codes,
                on_exit=lambda: on_exit_calls.append(True),
            )
            msg = "method={}, valid_exit_codes={}".format(method, valid_exit_codes)
            assert exit_code == 3, msg
            assert stdout == "out\n", msg
            assert stderr == "err", msg
            assert on_exit_calls == [True], msg


def test_on_exit():
    def on_exit():
        global ON_EXIT_CALLED
        ON_EXIT_CALLED = True

    exit_code, _ = command_runner(PING_CMD, on_exit=on_exit)
    assert exit_code == 0, "Exit code is not null"
    assert ON_EXIT_CALLED is True, "On exit was never called"


def test_no_close_queues():
    """
    Test no_close_queues
    """

    stdout_queue = queue.Queue()
    stderr_queue = queue.Queue()
    thread_result = command_runner_threaded(
        PING_CMD_AND_FAILURE,
        method="poller",
        shell=True,
        stdout=stdout_queue,
        stderr=stderr_queue,
        no_close_queues=True,
    )

    print("Begin to read queues")
    read_stdout = read_stderr = True
    wait_period = 50  # let's have 100 rounds of 2x timeout 0.1s = 10 seconds, which should be enough for exec to terminate
    while read_stdout or read_stderr:
        try:
            stdout_line = stdout_queue.get(timeout=0.1)
        except queue.Empty:
            pass
        else:
            if stdout_line is None:
                assert False, "STDOUT queue has been closed with no_close_queues"
            else:
                print("STDOUT:", stdout_line)

        try:
            stderr_line = stderr_queue.get(timeout=0.1)
        except queue.Empty:
            pass
        else:
            if stderr_line is None:
                assert False, "STDOUT queue has been closed with no_close_queues"
            else:
                print("STDERR:", stderr_line)
        wait_period -= 1
        if wait_period < 1:
            break

    while True:
        done = thread_result.done()
        print("Thread is done:", done)
        if done:
            break
        sleep(1)

    exit_code, _ = thread_result.result()
    assert exit_code == 0, "We did not succeed in running the thread"


def test_low_priority():
    def check_low_priority(process):
        niceness = psutil.Process(process.pid).nice()
        io_niceness = psutil.Process(process.pid).ionice()
        if os.name == "nt":
            assert niceness == 16384, "Process low prio niceness not properly set: {}".format(
                niceness
            )
            assert io_niceness == 1, "Process low prio io niceness not set properly: {}".format(
                io_niceness
            )
        else:
            assert niceness == 15, "Process low prio niceness not properly set: {}".format(
                niceness
            )
            assert io_niceness == 3, "Process low prio io niceness not set properly: {}".format(
                io_niceness
            )
        print("Nice !")

    def command_runner_thread():
        return command_runner_threaded(
            PING_CMD,
            priority="low",
            io_priority="low",
            process_callback=check_low_priority,
        )

    thread = threading.Thread(target=command_runner_thread, args=())
    thread.daemon = True  # thread dies with the program
    thread.start()


def test_high_priority():
    def check_high_priority(process):
        niceness = psutil.Process(process.pid).nice()
        io_niceness = psutil.Process(process.pid).ionice()
        if os.name == "nt":
            assert niceness == 128, "Process high prio niceness not properly set: {}".format(
                niceness
            )
            # So se actually don't test this here, since high prio cannot be set on Windows unless
            # we have NtSetInformationProcess privilege
            # assert io_niceness == 3, "Process high prio io niceness not set properly: {}".format(
            #    io_niceness
            # )
        else:
            assert niceness == -15, "Process high prio niceness not properly set: {}".format(
                niceness
            )
            assert io_niceness == 1, "Process high prio io niceness not set properly: {}".format(
                io_niceness
            )
        print("Nice !")

    def command_runner_thread():
        return command_runner_threaded(
            PING_CMD,
            priority="high",
            process_callback=check_high_priority,
        )

    thread = threading.Thread(target=command_runner_thread, args=())
    thread.daemon = True  # thread dies with the program
    thread.start()


def test_heartbeat():
    # Log capture class, blatantly copied from https://stackoverflow.com/a/37967421/2635443
    class TailLogHandler(logging.Handler):

        def __init__(self, log_queue):
            logging.Handler.__init__(self)
            self.log_queue = log_queue

        def emit(self, record):
            self.log_queue.append(self.format(record))


    class TailLogger(object):

        def __init__(self, maxlen):
            self._log_queue = collections.deque(maxlen=maxlen)
            self._log_handler = TailLogHandler(self._log_queue)

        def contents(self):
            return "\n".join(self._log_queue)

        @property
        def log_handler(self):
            return self._log_handler

    tail = TailLogger(10)

    formatter = logging.Formatter(
        "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
    )

    log_handler = tail.log_handler
    log_handler.setFormatter(formatter)
    logger.addHandler(log_handler)  # Add the handler to the logger
    logger.setLevel(logging.INFO)

    exit_code, output = command_runner(
        PING_CMD_10S, heartbeat=2, shell=False
    )
    log_contents = tail.contents()
    print("LOGS:\n", log_contents)
    print("END LOGS")
    print("COMMAND_OUTPUT:\n", output)
    assert exit_code == 0, "Exit code should be 0 for ping command with heartbeat"
    # We should have a modulo 2 heeatbeat
    assert (
        "Still running command after 4 seconds" in log_contents
    ), "Output should have heartbeat"


if __name__ == "__main__":
    print("Example code for %s, %s" % (__intname__, __build__))

    test_standard_ping_with_encoding()
    test_standard_ping_with_default_encoding()
    test_standard_ping_with_encoding_disabled()
    test_timeout()
    test_timeout_with_subtree_killing()
    test_no_timeout()
    test_live_output()
    test_not_found()
    test_file_output()
    test_file_output_returns_when_command_ends()
    test_log_replace()
    test_valid_exit_codes()
    test_unix_only_split_command()
    test_create_no_window()
    test_read_file()
    test_stop_on_argument()
    test_stop_on_respects_check_interval()
    test_poller_silent_stream()
    test_poller_big_output()
    test_poller_stop_on_after_exit()
    test_poller_binary_live_output()
    test_no_process_left_running()
    test_process_ends_while_killing_it()
    test_background_child_keeps_output_open()
    test_slow_stop_on()
    test_bogus_arguments_do_not_launch_command()
    test_process_callback()
    test_stream_callback()
    test_queue_output()
    test_queue_non_threaded_command_runner()
    test_double_queue_threaded_stop()
    test_deferred_command()
    test_powershell_output()
    test_null_redir()
    test_split_streams()
    test_split_streams_with_failing_command()
    test_on_exit()
    test_no_close_queues()
    test_low_priority()
    test_high_priority()
    test_heartbeat()

