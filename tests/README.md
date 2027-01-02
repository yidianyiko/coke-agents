# Test maintenance

Run the unit suite against an isolated database, never the production database:

```bash
env COKE_MONGODB_HOST=127.0.0.1 COKE_MONGODB_PORT=27018 \
  COKE_MONGODB_NAME=coke_test_cleanup_20261018 \
  .venv/bin/python -m pytest tests/unit -q -o addopts='' --durations=15
```

Use the project's installed Python environment in place of `.venv` when needed.
The database must already be running. Do not point this command at a live service's
database. This command covers `tests/unit`, not the whole `tests` tree; live-model
and other optional tests can skip, so keep the skip count in reports.

For a change in one area, run its test files first and run the full unit suite
before claiming regression validation. To inspect the collected inventory:

```bash
.venv/bin/python -m pytest tests/unit --collect-only -q -o addopts=''
```

Collected cases include parameterized inputs. They are not the number of
independent test functions, and a large count alone does not establish redundancy.
Before deleting an apparent duplicate, compare the fixture setup, inputs,
implementation under test, side effects, and assertions. The same assertion on
different protocol adapters or with different parameter lists is useful coverage.

For async failure-isolation tests, trigger the failure deterministically and
observe the exception-handling path. A task merely surviving a fixed delay also
passes when the channel is disabled or the failing operation never ran. Cancel
and await test-owned tasks in `finally` so they cannot leak into later tests.

The [2026-10-18 audit](../docs/verification/test-suite-maintenance-2026-10-18.md)
records the inventory, removed duplicates, failure-path controls, and comparable
before/after suite runs. Test discovery and the default coverage policy were
unchanged.

## Calendar reminders

Run the reminder regressions with an isolated MongoDB instance.

```bash
env COKE_MONGODB_HOST=127.0.0.1 COKE_MONGODB_PORT=27018 \
  COKE_MONGODB_NAME=coke_test_calendar COKE_QUEUE_MODE=poll \
  .venv/bin/python -m pytest -q tests/unit/test_time_assembly.py \
  tests/unit/test_time_components_integration.py tests/unit/test_update_component_merge.py \
  tests/unit/test_reminder_creation_outcome.py
```

Check the original wording and the extracted components together. A request for
“半年以后” shifts the local date by six calendar months. Use the last day of the
target month if needed. With no time of day, creation uses 09:00 and an offset
update keeps the stored clock. Verify the timestamp, duplicate handling and
cross-year reply. A failed write must produce no success promise or scheduled
follow-up. These tests supply the model's tool arguments and send no WeChat messages.

### Monthly recurrence and polling

Run the tool and scheduler tests against an isolated local MongoDB instance.

```bash
env COKE_MONGODB_HOST=127.0.0.1 COKE_MONGODB_PORT=27018 \
  COKE_MONGODB_NAME=coke_test_calendar COKE_QUEUE_MODE=poll \
  .venv/bin/python -m pytest -q -o addopts='' tests/unit/test_monthly_schedule.py \
  tests/integration/test_monthly_poll.py
```

Monthly schedules retain `recurrence.month_day` as `"last"` or an integer from 1
to 31. A missing numeric day falls on the final day of a short month. The
original number is used again the next month. A legacy monthly record without
a day uses its next trigger's local day, persisted on the first reschedule.
Explicit month-end requests retain `"last"` even if a fixed date coincides.

The integration test uses a temporary database, the real due-reminder poll,
delivery rendering and completion code. It replaces the chat and outbound
transport and checks early, due and repeat polls, including simultaneous daily
and monthly reminders. No WeChat messages are sent.

### Delivery settlement

Run the product journey reproductions against a dedicated loopback MongoDB.
The script creates a disposable database and stubs the Ecloud API calls.

```bash
PYTHONPATH=src .venv/bin/python audit/verify_product_journeys.py --mongo-port 27099
```

For receipt ordering and partial delivery, read the three results named
`receipt_arrives_before_link`, `rejection_is_already_terminal` and
`only_one_segment_accepted`. The exit status reflects every audited journey.

The integration cases in `tests/integration/test_eval_delivery.py` also exercise
the production rendering path. Grouped reminders share one text message with
every stored title and an explicit mapping from the message to the reminders it
covers. Settlement uses the stored channel result for the required message and
applies each occurrence's transition once. Ecloud acceptance represents the
provider's response to the send request.
