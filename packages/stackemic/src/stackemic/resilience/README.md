# `stackemic.resilience`

Circuit-breaker utilities for unstable external dependencies.

## Who should use this
Use when your endpoint depends on third-party services that can fail or degrade (payments, AI APIs, webhooks, external search).

## Installation
```bash
pip install circuitbreaker
```

## End-to-end DX
```python
from stackemic import Model, POST, Session
from stackemic.resilience import circuit_breaker


@circuit_breaker(name="payments", failure_threshold=3, recovery_timeout=60)
async def charge_customer(amount):
    return await payment_provider.charge(amount)


class Billing(Model):
    __tablename__ = "billing"

    @POST
    async def charge(self, amount: int):
        result = await charge_customer(amount)
        Session.query(Billing).all()
        return {"status": result["status"]}
```

## Production checklist
- One breaker name per dependency boundary.
- Add fallback behavior for user-safe degraded mode.
- Monitor breaker open/half-open transitions.
