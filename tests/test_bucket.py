"""A bucket: what is there stays as it is, and whoever comes second is told so.

The same promises are asked of the fake that other tests use, of the stand-in for Cloud Storage,
and, where AXD_TEST_LAKE names one, of a real bucket with the rights that a landing has.
"""

import json
import os
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from uuid import uuid4

import pytest
from support import MemoryBucket, service, storage_stand_in

from axdemand.bucket import Bucket, GoogleBucket, _credentials, md5_of
from axdemand.errors import BucketError, NameTaken

# The library sends what is larger than 8 MB another way: it asks where to first.
LARGE = 9_000_000


def real_bucket() -> GoogleBucket:
    """A path of its own in the bucket of AXD_TEST_LAKE. What is left there, the bucket removes."""
    address = service("AXD_TEST_LAKE", "Google Cloud Storage")
    return GoogleBucket(f"{address}/{uuid4().hex}", os.environ.get("AXD_TEST_LAKE_ACCOUNT", ""))


@pytest.fixture(
    params=[
        "fake",
        pytest.param("stand-in", marks=pytest.mark.storage),
        pytest.param("real", marks=pytest.mark.cloud),
    ]
)
def bucket(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Bucket:
    if request.param == "fake":
        return MemoryBucket()
    if request.param == "real":
        return real_bucket()
    return storage_stand_in(service("AXD_TEST_STORAGE", "Cloud Storage"), monkeypatch)


def a_file(folder: Path, content: bytes) -> Path:
    path = folder / uuid4().hex
    path.write_bytes(content)
    return path


def test_what_is_put_there_comes_back(bucket: Bucket, tmp_path: Path) -> None:
    file = a_file(tmp_path, b"one night")
    bucket.create("ax/log/00001.json", file)
    assert bucket.read("ax/log/00001.json") == b"one night"
    bucket.fetch("ax/log/00001.json", tmp_path / "copy")
    assert (tmp_path / "copy").read_bytes() == b"one night"
    assert bucket.listing("ax/") == {"ax/log/00001.json": md5_of(file)}


@pytest.mark.parametrize("size", [0, 1000, LARGE])
def test_what_is_there_is_never_replaced(bucket: Bucket, tmp_path: Path, size: int) -> None:
    first, other = a_file(tmp_path, os.urandom(size)), a_file(tmp_path, os.urandom(size + 1))
    bucket.create("night", first)
    # The same once more is what a request looks like whose answer was lost.
    bucket.create("night", first)
    with pytest.raises(NameTaken, match=f"^{bucket.address}/night is there and holds something"):
        bucket.create("night", other)
    assert bucket.listing("") == {"night": md5_of(first)}


def test_of_many_who_want_a_name_one_gets_it(bucket: Bucket, tmp_path: Path) -> None:
    files = [a_file(tmp_path, number.to_bytes()) for number in range(8)]

    def is_mine(file: Path) -> bool:
        try:
            bucket.create("the next number", file)
        except NameTaken:
            return False
        return True

    with ThreadPoolExecutor(len(files)) as pool:
        won = list(pool.map(is_mine, files))
    assert won.count(True) == 1
    assert bucket.read("the next number") == files[won.index(True)].read_bytes()


def test_a_listing_has_what_begins_like_this_in_order(bucket: Bucket, tmp_path: Path) -> None:
    names = [
        "ax/log/00002.json",
        "ax/log/00010.json",
        "ax/log/00001.json",
        "ax/logs",
        "carrier/log/1",
    ]
    for name in names:
        bucket.create(name, a_file(tmp_path, name.encode()))
    assert list(bucket.listing("ax/log/")) == sorted(names[:3])
    assert set(bucket.listing("")) == set(names)
    assert bucket.listing("nothing") == {}


def test_what_is_not_there_is_named(bucket: Bucket, tmp_path: Path) -> None:
    for read in (bucket.read, lambda name: bucket.fetch(name, tmp_path / "copy")):
        with pytest.raises(BucketError, match=f"^{bucket.address}: .*nowhere") as raised:
            read("nowhere")
        assert "\n" not in str(raised.value)


@pytest.mark.storage
def test_a_path_in_a_bucket_does_not_see_its_neighbours(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    here = storage_stand_in(service("AXD_TEST_STORAGE", "Cloud Storage"), monkeypatch)
    longer, whole = GoogleBucket(f"{here.address}0/"), GoogleBucket(here.address.rpartition("/")[0])
    here.create("night", a_file(tmp_path, b"ours"))
    longer.create("night", a_file(tmp_path, b"theirs"))
    assert (here.read("night"), longer.read("night")) == (b"ours", b"theirs")
    assert (list(here.listing("")), list(longer.listing(""))) == (["night"], ["night"])
    path = here.address.rpartition("/")[2]
    assert list(whole.listing(path)) == [f"{path}/night", f"{path}0/night"]


@pytest.mark.cloud
def test_the_account_that_lands_can_neither_replace_nor_delete(tmp_path: Path) -> None:
    """Of the real bucket only: the stand-in lets anybody do anything."""
    from google.api_core.exceptions import Forbidden

    bucket = real_bucket()
    bucket.create("night", a_file(tmp_path, b"as it was landed"))
    there = bucket._bucket.blob(f"{bucket._path}night")
    for harm in (lambda: there.upload_from_string(b"something else"), there.delete):
        with pytest.raises(Forbidden):
            harm()
    assert bucket.read("night") == b"as it was landed"


# What the stand-in does not do ------------------------------------------------------------------


@contextmanager
def storage_that_says_403(md5: str | None) -> Iterator[str]:
    """Refuses to make an object, as Google may do when the account must not replace one."""

    class Answers(BaseHTTPRequestHandler):
        def _say(self, status: int, body: dict[str, object]) -> None:
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            text = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(text)))
            self.end_headers()
            self.wfile.write(text)

        def do_POST(self) -> None:
            self._say(403, {"error": {"code": 403, "message": "it may not"}})

        def do_GET(self) -> None:
            if md5 is None:
                self._say(404, {"error": {"code": 404, "message": "nothing"}})
            else:
                self._say(200, {"name": "night", "bucket": "lake", "md5Hash": md5})

        def log_message(self, *_: object) -> None: ...

    with HTTPServer(("127.0.0.1", 0), Answers) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{server.server_port}"
        server.shutdown()


def test_a_403_is_a_name_that_is_taken_only_if_something_is_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mine, other = a_file(tmp_path, b"mine"), a_file(tmp_path, b"another")

    def create(md5: str | None) -> None:
        with storage_that_says_403(md5) as address:
            monkeypatch.setenv("STORAGE_EMULATOR_HOST", address)
            GoogleBucket("gs://lake").create("night", mine)

    create(md5_of(mine))
    with pytest.raises(NameTaken):
        create(md5_of(other))
    with pytest.raises(BucketError, match=r"^gs://lake: 403 .*it may not"):
        create(None)


def test_a_server_that_does_not_answer_is_one_line(monkeypatch: pytest.MonkeyPatch) -> None:
    from google.cloud.storage.retry import DEFAULT_RETRY

    monkeypatch.setattr(DEFAULT_RETRY, "_timeout", 0.1)
    monkeypatch.setenv("STORAGE_EMULATOR_HOST", "http://127.0.0.1:1")
    with pytest.raises(BucketError, match=r"^gs://lake/demo: .*Connection refused") as raised:
        GoogleBucket("gs://lake/demo").listing("ax/")
    assert "\n" not in str(raised.value)


def test_a_person_acts_as_the_account_in_the_accounts_own_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    signed_in = {
        "type": "authorized_user", "client_id": "id", "client_secret": "secret",
        "refresh_token": "token", "quota_project_id": "the-last-project-of-gcloud",
    }  # fmt: skip
    file = a_file(tmp_path, json.dumps(signed_in).encode())
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(file))
    acting = _credentials("axd-landing@chain-lake.iam.gserviceaccount.com")
    assert acting.service_account_email == "axd-landing@chain-lake.iam.gserviceaccount.com"
    assert acting._source_credentials.quota_project_id == "chain-lake"
    assert acting._target_scopes == ["https://www.googleapis.com/auth/devstorage.read_write"]


def test_whoever_is_not_signed_in_is_told_how(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in ("GOOGLE_APPLICATION_CREDENTIALS", "STORAGE_EMULATOR_HOST"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CLOUDSDK_CONFIG", str(tmp_path))
    monkeypatch.setenv("NO_GCE_CHECK", "true")
    with pytest.raises(BucketError, match="default credentials were not found"):
        GoogleBucket("gs://lake").listing("")
