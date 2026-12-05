#!/usr/bin/env python3

import http.client, json, threading

HTTP_ERRORS = (OSError, http.client.HTTPException, json.JSONDecodeError)


class HeldHttp:
    def __init__(self, host, port=None, timeout=5, tls=False, context=None):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.tls = tls
        self.context = context
        self._lock = threading.Lock()
        self._conn = None

    def _open(self):
        cls = http.client.HTTPSConnection if self.tls else http.client.HTTPConnection
        kw = {"timeout": self.timeout}
        if self.tls and self.context is not None:
            kw["context"] = self.context
        return cls(self.host, self.port, **kw)

    def _close(self):
        conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    def close(self):
        with self._lock:
            self._close()

    def connect(self):
        with self._lock:
            if self._conn is None:
                self._conn = self._open()
            if self._conn.sock is None:
                self._conn.connect()

    def _request(self, method, path, body, headers):
        if self._conn is None:
            self._conn = self._open()
        try:
            self._conn.request(method, path, body=body, headers=headers or {})
            resp = self._conn.getresponse()
            data = resp.read()
            return resp.status, data
        except BaseException:
            self._close()
            raise

    def request(self, method, path, body=None, headers=None):
        with self._lock:
            return self._request(method, path, body, headers)

    def request_json(self, method, path, body=None, headers=None):
        with self._lock:
            status, data = self._request(method, path, body, headers)
            try:
                parsed = json.loads(data) if data else {}
            except json.JSONDecodeError:
                self._close()
                raise
            return status, parsed
