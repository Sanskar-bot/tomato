# Walkthrough

## Phase 1: skeleton
- `app/main.py`: starts the API, gives every request an ID, serves `/health`.
- `app/errors.py`: one error shape for every failure.
- `app/schema.sql`: the tables. `one_pending_offer` makes Postgres refuse a second pending offer for an order.
- `app/dispatch/worker.py`: a separate process, so dispatch never runs inside an HTTP request.
- `start.sh`: runs the API and the worker in one container.
