"""Bounded local transport for the OpenSCAD numeric-template renderer."""

import atexit
import json
import os
from pathlib import Path
import selectors
import subprocess
from threading import Lock
from time import monotonic


class SolidWorkerError(RuntimeError):
    pass


class SolidWorker:
    def __init__(self, timeout=5.):
        self._timeout = timeout
        self._lock = Lock()
        self._process = None
        self._command = None
        self._request_id = 0
        self._failures = 0
        atexit.register(self.close)
        if hasattr(os, 'register_at_fork'):
            os.register_at_fork(after_in_child=self._after_fork)

    def _after_fork(self):
        # A forked Python child must never share the parent's renderer pipes.
        if self._process is not None:
            self._process.stdin.close()
            self._process.stdout.close()
        self._process = None
        self._failures = 0
        self._lock = Lock()

    def _stop(self, terminate=False):
        process, self._process = self._process, None
        if process is None:
            return
        process.stdin.close()
        try:
            if terminate and process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=.25)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        finally:
            process.stdout.close()

    def close(self):
        with self._lock:
            self._stop()

    def _exchange(self, outgoing):
        process = self._process
        inbox = bytearray()
        deadline = monotonic() + self._timeout
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdin, selectors.EVENT_WRITE)
            selector.register(process.stdout, selectors.EVENT_READ)
            while monotonic() < deadline:
                for key, event in selector.select(max(0., deadline - monotonic())):
                    try:
                        if event & selectors.EVENT_WRITE:
                            outgoing = outgoing[os.write(key.fd, outgoing):]
                            if not outgoing:
                                selector.unregister(key.fileobj)
                        else:
                            part = os.read(key.fd, 65_536)
                            if not part:
                                raise SolidWorkerError('OpenSCAD worker closed its response pipe')
                            inbox.extend(part)
                            if len(inbox) > 262_144:
                                raise SolidWorkerError('OpenSCAD worker reply exceeded 256 KiB')
                            if inbox.endswith(b'\n'):
                                return json.loads(inbox)
                    except BlockingIOError:
                        continue
        raise SolidWorkerError('OpenSCAD worker timed out')

    def render(self, node, script: Path, kind, parameters):
        with self._lock:
            if self._failures >= 2:
                raise SolidWorkerError('OpenSCAD worker unavailable for this process')
            self._request_id += 1
            identifier = self._request_id
            request = json.dumps(dict(id=identifier, kind=kind, parameters=parameters),
                                 allow_nan=False, separators=(',', ':')).encode() + b'\n'
            if len(request) > 4096:
                raise SolidWorkerError('OpenSCAD worker request exceeded 4 KiB')
            try:
                command = (node, str(script), '--worker')
                if self._process is not None and (self._command != command or self._process.poll() is not None):
                    self._stop()
                if self._process is None:
                    self._process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                     stderr=subprocess.DEVNULL, bufsize=0)
                    self._command = command
                    os.set_blocking(self._process.stdin.fileno(), False)
                    os.set_blocking(self._process.stdout.fileno(), False)
                response = self._exchange(memoryview(request))
                if (not isinstance(response, dict) or response.get('id') != identifier
                        or type(response.get('retire')) is not bool or not isinstance(response.get('off'), str)
                        or not response['off'].startswith('OFF ')):
                    raise SolidWorkerError('OpenSCAD worker returned an invalid OFF response')
                if response['retire']:
                    self._stop()
                self._failures = 0
                return response['off']
            except (OSError, ValueError, SolidWorkerError) as error:
                self._failures += 1
                self._stop(terminate=True)
                raise SolidWorkerError('OpenSCAD worker failed') from error
