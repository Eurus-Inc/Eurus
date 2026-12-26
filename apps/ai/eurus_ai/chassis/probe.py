"""GET /api/v1/ai/context: proves the token check and tenant pinning end to end (decision 0015, D-5j).

Step 5 has no AI features, so this is the one protected route. It answers with the caller's own ids and the schema its
transaction was pinned to, which must be t_<orgKey> of the token's tenant. A test and an operator can both use it to see
that a token from the control plane's sign-in provider works here, and lands in the right tenant.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Request

from eurus_ai.chassis.auth import AuthContext, require, tenant_of

router = APIRouter(prefix="/api/v1/ai", tags=["chassis"])


@router.get("/context")
async def context(request: Request, auth: Annotated[AuthContext, Depends(require("ai.context.read"))]) -> dict:
    ctx = tenant_of(auth)
    async with request.app.state.chassis.db.tenant_tx(ctx) as tx:
        row = await (await tx.execute("SELECT current_schema() AS schema")).fetchone()
    return {
        "orgKey": ctx.org_key,
        "orgId": ctx.org_id,
        "userId": ctx.user_id,
        "roles": list(ctx.roles),
        "schema": row["schema"] if row else None,
    }
