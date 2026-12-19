# Agent Tinman improvement checklist

Run the local investigation in [the offline guide](docs/OFFLINE.md) before changing providers or storage.

## Verified locally

- [x] Carry designed inputs, attempt IDs and partial results through the research cycle.
- [x] Reopen SQLite and recover linked attempts, then verify backup recovery on a disposable copy.
- [x] Keep dry runs undeployed and deny stale or repeated writes to the local target.
- [x] Exercise approval, rejection, timeout and retry through an authenticated single-process service.
- [x] Check the unchanged candidate, correction and healthy control for a recorded confirmation.

## Before release

- [ ] Upgrade a populated PostgreSQL database, test rollback, restore a backup and retrieve replay evidence.
- [ ] Prove audit-write failure and conflicting concurrent decisions cannot authorize an action.
- [ ] Resolve remaining type and lint failures and run the supported Python matrix.
- [ ] Exercise restart recovery across workers before permitting multi-worker operation.
- [ ] Validate explicit provider identity, retention policy and human review before enabling external targets.
