# eip7-delegatecall-sim

A pure-Python simulator of **EIP-7 DELEGATECALL** (opcode `0xf4`, Homestead):
running another contract's code in the caller's context — the caller's
storage, the original `msg.sender` and `msg.value`, and no ETH moved. It is
the opcode behind upgradeable proxies, and behind their classic
storage-collision bugs.

## What's inside

- `Frame` — one execution frame made explicit: `code_address` supplies the
  code, `storage_address` supplies the storage (and is `address(this)`),
  `sender` / `value` are what the code sees as `msg.sender` / `msg.value`.
- `context_for()` — the child frame each call flavour creates, side by side:
  `CALL` (target's code + storage, caller as sender, ETH moves), `CALLCODE`
  (target's code, caller's storage, caller as sender), and `DELEGATECALL`
  (target's code, caller's storage, sender/value inherited).
- `World` — contracts with code, storage and balances; `call()`,
  `delegatecall()` and the `proxy_call()` upgradeable-proxy pattern, with
  storage rollback when a frame reverts.
- Gas history: 40 gas at Homestead, 700 after the EIP-150 repricing, then
  2600 cold / 100 warm under EIP-2929 — and never CALL's 9000 value-transfer
  or 25000 new-account surcharges, since no ETH moves.
- Fork gating (`available_in`): DELEGATECALL does not exist on Frontier.
- Two demo logic contracts: a counter (slot 0) with a `whoami` context
  reporter, and an owner-in-slot-0 logic that clobbers a proxy's
  implementation pointer — the storage-collision footgun, in a doctest.

## Run it

```sh
python3 eip7.py            # demo: proxy increments, upgrade, revert rollback
python3 -m doctest eip7.py # test suite
```

Zero dependencies; Python 3.10+.
