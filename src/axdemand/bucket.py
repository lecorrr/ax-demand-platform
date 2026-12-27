"""A bucket of Google Cloud Storage, as far as the lake needs one.

An object can be made if there is none of its name, read, and listed. Nothing here replaces or
deletes anything, and the account that lands has no right to do so either: infra/lake.tf.
"""

import base64
import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from axdemand.errors import BucketError, NameTaken

if TYPE_CHECKING:
    from google.cloud import storage

ANY_SERVICE = "https://www.googleapis.com/auth/cloud-platform"
STORAGE_ONLY = "https://www.googleapis.com/auth/devstorage.read_write"
# Google answers with whole pages. This much of one says what is wrong.
LETTERS_OF_AN_ERROR = 500


class Bucket(Protocol):
    """Where the lake is when it is not on this machine."""

    # What a person calls it by, such as gs://BUCKET/PATH.
    address: str

    def create(self, name: str, file: Path) -> None:
        """See to it that an object of this name holds what the file does.

        Raises NameTaken if it holds something else, and changes nothing.
        """

    def read(self, name: str) -> bytes: ...

    def fetch(self, name: str, to: Path) -> None: ...

    def listing(self, prefix: str) -> dict[str, str]:
        """Every name that starts like this, in order, with the MD5 of what is under it."""


def md5_of(path: Path) -> str:
    """The hash Google knows an object by, written as Google writes it."""
    with path.open("rb") as file:
        digest = hashlib.file_digest(file, lambda: hashlib.md5(usedforsecurity=False))
    return base64.b64encode(digest.digest()).decode()


class GoogleBucket:
    """The names in a bucket that begin with the path of its address, for one account."""

    def __init__(self, address: str, account: str = "") -> None:
        self.address = address.rstrip("/")
        self._bucket_name, _, path = self.address.removeprefix("gs://").partition("/")
        self._path = f"{path}/" if path else ""
        self._account = account

    @cached_property
    def _bucket(self) -> "storage.Bucket":
        """Google's library, imported when it is first needed: that takes most of a second."""
        from google.cloud import storage

        client = storage.Client(project=None, credentials=_credentials(self._account))
        return client.bucket(self._bucket_name)

    def create(self, name: str, file: Path) -> None:
        from google.api_core.exceptions import Forbidden, PreconditionFailed

        with self._errors_as_ours():
            try:
                self._bucket.blob(self._path + name).upload_from_filename(
                    str(file), if_generation_match=0
                )
            except (PreconditionFailed, Forbidden):
                # There is one. An account that may not replace anything can be told so with a 403.
                # Often it is our own: made by a request whose answer was lost, and then sent again.
                there = self._bucket.get_blob(self._path + name)
                if there is None:
                    raise
                if there.md5_hash != md5_of(file):
                    raise NameTaken(
                        f"{self.address}/{name} is there and holds something else"
                    ) from None

    def read(self, name: str) -> bytes:
        with self._errors_as_ours():
            content: bytes = self._bucket.blob(self._path + name).download_as_bytes()
        return content

    def fetch(self, name: str, to: Path) -> None:
        with self._errors_as_ours():
            self._bucket.blob(self._path + name).download_to_filename(str(to))

    def listing(self, prefix: str) -> dict[str, str]:
        with self._errors_as_ours():
            found = self._bucket.client.list_blobs(
                self._bucket,
                prefix=self._path + prefix,
                fields="items(name,md5Hash),nextPageToken",
            )
            return {blob.name.removeprefix(self._path): blob.md5_hash for blob in found}

    @contextmanager
    def _errors_as_ours(self) -> Iterator[None]:
        from google.api_core.exceptions import GoogleAPIError
        from google.auth.exceptions import GoogleAuthError
        from google.cloud.storage.exceptions import DataCorruption, InvalidResponse

        try:
            yield
        except (GoogleAPIError, GoogleAuthError, InvalidResponse, DataCorruption, OSError) as error:
            said = " ".join(str(error).split())[:LETTERS_OF_AN_ERROR]
            raise BucketError(f"{self.address}: {said or type(error).__name__}") from error


def _credentials(account: str) -> Any:
    """Whoever is signed in on this machine, or that person acting as the account for an hour."""
    if not account:
        return None  # Google's library finds out by itself
    import google.auth
    from google.auth import impersonated_credentials

    # Asked for in the account's own project, and not in the one gcloud was last used with.
    project = account.partition("@")[2].partition(".")[0]
    person, _ = google.auth.default(scopes=[ANY_SERVICE], quota_project_id=project)
    return impersonated_credentials.Credentials(  # type: ignore[no-untyped-call]
        source_credentials=person, target_principal=account, target_scopes=[STORAGE_ONLY]
    )
