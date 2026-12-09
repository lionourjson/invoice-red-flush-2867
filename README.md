# Invoice red flush service

FastAPI workflow for whole-invoice red flushing, required approvals, installment status updates, reissue links, and audit records. All test records are generated UUIDs.

## Run

Use Python 3.11 or later. Set `DATABASE_URL` for the PostgreSQL 16 database, or use the default local test database URL in `alembic.ini`.

```powershell
python -m pip install -r requirements.txt
alembic upgrade head
uvicorn app.main:app --reload
```

Caller identity currently comes from `user-id` and `role` request headers as an S2-IAM stub. Replace `get_actor` with the IAM identity and role/scope dependency. `AuditLog` is the S2-AUDIT stub and can be replaced by the audit service. `red_flush_provider` is the provider adapter stub; replace it with the invoicing-provider `red_flush` call. `InstallmentState` is a local adapter table representing the host installment status field.

Cross-month owner approval is enabled by default. Set `CROSS_MONTH_OWNER_APPROVAL_REQUIRED=false` to disable that rule for deployments whose policy allows it.

## Test

Tests require PostgreSQL 16 and the `clawhunt_2867_test` database. Create the database, set `DATABASE_URL` if needed, run `alembic upgrade head`, then run:

```powershell
pytest -q
```

The test fixture checks that the database is at migration `0001_red_flush`. Six test cases cover the four acceptance criteria, the configurable cross-month rule, the required explanation for `other`, and the financial role check. The cross-month test mocks the provider and checks that it receives no call until the venue owner approves.
