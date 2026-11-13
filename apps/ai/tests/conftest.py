import os
import time
import uuid
from types import SimpleNamespace

import jwt
import psycopg
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from eurus_ai.chassis.auth import forget_orgs
from eurus_ai.chassis.db import Database, set_db
from eurus_ai.chassis.ids import uuid7
from eurus_ai.chassis.outbox import poll_once, publish
from eurus_ai.chassis.platform_sql import PLATFORM_SQL
from eurus_ai.chassis.tenant import TenantContext
from eurus_ai.chassis.tenant_schema import forget_tenant
from eurus_ai.modules.ingestion.service import UPLOADED, handle_uploaded

POSTGRES_URL = os.environ.get("EURUS_PLATFORM_POSTGRES_URL", "postgresql://eurus:eurus@localhost:5432/eurus")
ISSUER = "http://test-issuer"


@pytest.fixture(scope="session", autouse=True)
def platform(tmp_path_factory):
    key = ec.generate_private_key(ec.SECP256R1())
    private_pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    public_pem = (
        key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    objects = tmp_path_factory.mktemp("objects")
    os.environ.update(
        {
            "EURUS_PLATFORM_POSTGRES_URL": POSTGRES_URL,
            "EURUS_PLATFORM_OIDC_ISSUER": ISSUER,
            "EURUS_PLATFORM_JWT_PUBLIC_KEY": public_pem,
            "EURUS_PLATFORM_OBJECT_DIR": str(objects),
            "EURUS_MODEL_GATEWAY_PROVIDER": "local",
        }
    )
    with psycopg.connect(POSTGRES_URL, autocommit=True) as conn:
        conn.execute("SELECT pg_advisory_lock(7340001)")
        conn.execute(PLATFORM_SQL)
        conn.execute("SELECT pg_advisory_unlock(7340001)")

    def token(tid, oid=None, roles=("User",), sub=None, aud="eurus-api", iss=ISSUER, exp_in=300):
        now = int(time.time())
        claims = {
            "sub": sub or str(uuid7()),
            "iss": iss,
            "aud": aud,
            "iat": now,
            "exp": now + exp_in,
            "eurus.tid": tid,
            "eurus.roles": list(roles),
            "eurus.ctx": "api",
        }
        if oid:
            claims["eurus.oid"] = oid
        return jwt.encode(claims, private_pem, algorithm="ES256")

    return SimpleNamespace(token=token, objects=objects)


class Tenant:
    """A throwaway tenant: an org row and an empty schema, like the control plane leaves one after provisioning."""

    def __init__(self, platform):
        self.platform = platform
        self.org_key = f"t{uuid.uuid4().hex[:9]}"
        self.org_id = str(uuid7())
        with psycopg.connect(POSTGRES_URL, autocommit=True) as conn:
            conn.execute(
                "INSERT INTO platform.orgs (org_id, org_key, name) VALUES (%s, %s, %s)",
                (self.org_id, self.org_key, f"Org {self.org_key}"),
            )
            conn.execute(f'CREATE SCHEMA "t_{self.org_key}"')
        self.ctx = TenantContext(org_key=self.org_key, org_id=self.org_id, user_id="user-1", roles=("User",))

    def token(self, roles=("User",), sub=None, **kw):
        return self.platform.token(self.org_key, self.org_id, roles, sub, **kw)

    def drop(self):
        with psycopg.connect(POSTGRES_URL, autocommit=True) as conn:
            conn.execute(f'DROP SCHEMA IF EXISTS "t_{self.org_key}" CASCADE')
            conn.execute(
                "DELETE FROM platform.inbox WHERE event_id IN (SELECT id FROM platform.outbox WHERE org_key = %s)",
                (self.org_key,),
            )
            conn.execute("DELETE FROM platform.outbox WHERE org_key = %s", (self.org_key,))
            conn.execute("DELETE FROM platform.orgs WHERE org_key = %s", (self.org_key,))
        forget_tenant(self.org_key)


@pytest.fixture
def make_tenant(platform):
    made: list[Tenant] = []

    def factory() -> Tenant:
        t = Tenant(platform)
        made.append(t)
        return t

    yield factory
    for t in made:
        t.drop()
    forget_orgs()


@pytest.fixture
def tenant(make_tenant):
    return make_tenant()


@pytest.fixture
async def db():
    database = Database(POSTGRES_URL, max_size=4)
    await database.open()
    set_db(database)
    yield database
    set_db(None)
    await database.close()


async def index_document(db, platform, tenant, dataset_id, title, media_type, data: bytes, *, key_override=None):
    """Does what the dataset module does on upload (store the file, publish the event), then runs the worker once."""
    document_id = str(uuid7())
    object_key = key_override or f"t-{tenant.org_key}/{dataset_id}/{document_id}"
    if key_override is None:
        path = platform.objects / object_key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    async with db.transaction() as conn:
        await publish(
            conn,
            org_key=tenant.org_key,
            type=UPLOADED,
            subject=f"{tenant.org_key}/document/{document_id}",
            data={
                "datasetId": dataset_id,
                "documentId": document_id,
                "contentVersion": 1,
                "docType": media_type,
                "title": title,
                "objectKey": object_key,
            },
        )
    applied = await poll_once(db, "ingestion", [UPLOADED], handle_uploaded)
    return document_id, applied


def make_pdf(pages: list[str]) -> bytes:
    """A minimal valid PDF with one line of text per page."""
    objects: dict[int, bytes] = {3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"}
    kids = []
    for i, text in enumerate(pages):
        page_id, content_id = 4 + 2 * i, 5 + 2 * i
        kids.append(f"{page_id} 0 R")
        escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode()
        objects[content_id] = b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream"
        objects[page_id] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {content_id} 0 R "
            f"/Resources << /Font << /F1 3 0 R >> >> >>"
        ).encode()
    objects[1] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objects[2] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(pages)} >>".encode()
    out = bytearray(b"%PDF-1.4\n")
    offsets = {}
    for n in sorted(objects):
        offsets[n] = len(out)
        out += f"{n} 0 obj\n".encode() + objects[n] + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for n in sorted(objects):
        out += f"{offsets[n]:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)
