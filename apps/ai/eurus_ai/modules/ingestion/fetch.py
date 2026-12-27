"""Reading the uploaded file (step 7 design, sections 11.2 and 13; decisions D-7t and D-7w).

Three checks before a single byte reaches a parser:
  1. The key must be this tenant's and this document's: "t-<orgKey>/<datasetId>/<documentId>", exactly what the control
     plane writes. A key that names another tenant is refused (EUR-ING-1002) and logged as a security event: the event
     passed the tenant check, so either a bug or a forged event put it there.
  2. The size limit, checked before the bytes are read into memory (EUR-ING-1003).
  3. The content check: the real bytes must match the declared type, and must not be an archive, an executable or a
     script (content_check.py, EUR-ING-1005).
A file that is missing is EUR-ING-1001. A store that does not answer is transient (retried; EUR-ING-1004 at the end).
"""

import hashlib
import logging

from eurus_ai.chassis.objectstore import InvalidObjectKey, ObjectNotFound, ObjectStore, ObjectTooLarge
from eurus_ai.chassis.tenant import TenantContext

from .content_check import MalwareScanner, refusal_for
from .errors import PermanentFailure, TransientError
from .state import Upload

log = logging.getLogger("eurus_ai.ingestion")


async def fetch(
    store: ObjectStore, ctx: TenantContext, up: Upload, *, max_bytes: int, scanner: MalwareScanner | None = None
) -> tuple[bytes, str]:
    """The file's bytes and their SHA-256. Raises PermanentFailure or TransientError."""
    expected = f"{ctx.object_prefix}/{up.dataset_id}/{up.document_id}"
    if up.object_key != expected:
        log.error(
            "security: the uploaded event of document %s names a storage key outside its tenant or document",
            up.document_id,
            extra={"fields": {"document_id": up.document_id, "security": True}},
        )
        raise PermanentFailure("EUR-ING-1002")
    try:
        data = await store.get(up.object_key, max_bytes=max_bytes)
    except ObjectNotFound as err:
        raise PermanentFailure("EUR-ING-1001") from err
    except ObjectTooLarge as err:
        raise PermanentFailure("EUR-ING-1003") from err
    except InvalidObjectKey as err:
        raise PermanentFailure("EUR-ING-1002") from err
    except (OSError, TimeoutError) as err:
        raise TransientError("EUR-ING-1004", f"the file store failed: {type(err).__name__}") from err
    if not data:
        raise PermanentFailure("EUR-ING-1007")
    refusal = refusal_for(data, up.doc_type, scanner)
    if refusal is not None:
        log.warning(
            "document %s refused by the content check: %s",
            up.document_id,
            refusal.value,
            extra={"fields": {"document_id": up.document_id}},
        )
        raise PermanentFailure("EUR-ING-1005")
    return data, hashlib.sha256(data).hexdigest()
