"""네트워크 없이 드라이브·할 일·캘린더의 필요한 부분만 흉내 낸다."""

import hashlib
from datetime import datetime, timezone
import json
import re
import urllib.parse


def error(status, reason=""):
    return status, {}, json.dumps({"error": {"errors": [{"reason": reason}]}}).encode()


class FakeGoogle:
    def __init__(self):
        self.files, self.lists, self.tasks, self.events = {}, {}, {}, {}
        self.calls, self.sessions, self.faults = [], {}, []
        self.serial = 0

    def new_id(self, prefix):
        self.serial += 1
        return f"{prefix}{self.serial}"

    def count(self, method, part):
        return sum(1 for m, url in self.calls if m == method and part in url)

    def named(self, name):
        return [item for item in self.files.values() if item["name"] == name]

    def send(self, method, url, body=None, headers=None, timeout=60):
        assert headers["Authorization"] == "Bearer fake"
        self.calls.append((method, url))
        parsed = urllib.parse.urlparse(url)
        query = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        assert "permissions" not in parsed.path, "공유 설정을 건드리면 안 된다"
        fault = next((item for item in self.faults if item[0] == method and item[1] in url), None)
        after = None
        if fault:
            self.faults.remove(fault)
            if fault[2] == "lost":  # 처리는 됐지만 응답이 오지 않는다.
                after = TimeoutError()
            elif isinstance(fault[2], Exception):
                raise fault[2]
            else:
                return fault[2]
        reply = self.route(method, parsed.path, query, body, headers)
        if after:
            raise after
        return reply

    def ok(self, value):
        return 200, {}, json.dumps(value).encode()

    def route(self, method, path, query, body, headers):
        if path.startswith("/session/"):
            return self.chunk(path, body, headers)
        if path.startswith("/upload/drive/v3/files"):
            file_id = path.removeprefix("/upload/drive/v3/files").strip("/")
            assert (method == "PATCH") == bool(file_id)
            if query["uploadType"] == "resumable":
                session = f"/session/{self.new_id('s')}"
                self.sessions[session] = [{**json.loads(body), **({"id": file_id} if file_id else {})}, b""]
                return 200, {"location": f"https://www.googleapis.com{session}"}, b""
            boundary = re.search("boundary=(.+)", headers["Content-Type"]).group(1).encode()
            _, meta, media, _ = body.split(b"--" + boundary)
            meta = json.loads(meta.split(b"\r\n\r\n", 1)[1])
            return self.ok(self.create_file({**meta, **({"id": file_id} if file_id else {})}, media.split(b"\r\n\r\n", 1)[1][:-2]))
        data = json.loads(body) if body else {}
        if path == "/drive/v3/about":
            return self.ok({"storageQuota": {"limit": "1000", "usage": "400"}})
        if path == "/drive/v3/files":
            if method == "POST":
                return self.ok(self.create_file(data, b""))
            key = re.search("value='(.+?)'", query["q"]).group(1)
            return self.ok({"files": [item for item in self.files.values()
                                      if item["appProperties"].get("coolmemoKey") == key and not item["trashed"]]})
        if path.startswith("/drive/v3/files/"):
            item = self.files.get(path.rsplit("/", 1)[1])
            if not item:
                return error(404, "notFound")
            item.update(data)
            return self.ok(item)
        if path.startswith("/tasks/v1/users/@me/lists"):
            if method == "POST":
                item = {"id": self.new_id("list"), **data}
                self.lists[item["id"]] = item
                self.tasks[item["id"]] = {}
                return self.ok(item)
            return self.ok({"items": list(self.lists.values())})
        match = re.fullmatch(r"/tasks/v1/lists/([^/]+)/tasks(?:/(.+))?", path)
        if match:
            tasks = self.tasks.get(match.group(1))
            if tasks is None:
                return error(404)
            if method == "POST":
                item = {"id": self.new_id("task"), "status": "needsAction", **data}
                tasks[item["id"]] = item
                return self.ok(item)
            if method == "PATCH":
                tasks[match.group(2)].update(data)
                return self.ok(tasks[match.group(2)])
            assert query["showHidden"] == "true"
            items, start = list(tasks.values()), int(query.get("pageToken", 0))
            page = {"items": items[start:start + 2]}  # 쪽 나누기를 늘 거치게 작게 자른다.
            return self.ok({**page, **({"nextPageToken": str(start + 2)} if start + 2 < len(items) else {})})
        match = re.fullmatch(r"/calendar/v3/calendars/([^/]+)/events(?:/(.+))?", path)
        key = (match.group(1), match.group(2) or data.get("id"))
        if method == "POST":
            assert re.fullmatch("[a-v0-9]{5,1024}", data["id"])
            if key in self.events:
                return error(409, "duplicate")
            self.events[key] = data
        elif key not in self.events:
            return error(410 if method == "DELETE" else 404)
        elif method == "DELETE":
            del self.events[key]
            return 204, {}, b""
        else:
            self.events[key].update(data)
        return self.ok(self.events[key])

    def create_file(self, meta, data):
        now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        if "id" in meta:  # 있던 파일의 내용을 바꾼다.
            item = self.files[meta["id"]]
            item.update({"modifiedTime": now, **meta}, data=data.decode("utf-8", "replace"))
            return item
        item = {"id": self.new_id("file"), "trashed": False, "data": data.decode("utf-8", "replace"),
                "createdTime": now, "modifiedTime": now, **meta}
        item["webViewLink"] = f"https://drive.example/{item['id']}"
        if not meta.get("mimeType", "").startswith("application/vnd.google-apps"):
            item["sha256Checksum"] = hashlib.sha256(data).hexdigest()
        self.files[item["id"]] = item
        return item

    def chunk(self, path, body, headers):
        meta, data = self.sessions[path]
        match = re.fullmatch(r"bytes (?:(\d+)-(\d+)|\*)/(\d+)", headers["Content-Range"])
        if match.group(1):
            assert int(match.group(1)) == len(data)
            assert len(body) % (256 * 1024) == 0 or int(match.group(2)) + 1 == int(match.group(3))
            # 첫 조각은 일부만 받은 것으로 해서 이어 올리기를 거치게 한다.
            data += body[:256 * 1024] if not data and len(body) > 256 * 1024 else body
            self.sessions[path][1] = data
        if len(data) == int(match.group(3)):
            return self.ok(self.create_file(meta, data))
        return 308, ({"range": f"bytes=0-{len(data) - 1}"} if data else {}), b""
