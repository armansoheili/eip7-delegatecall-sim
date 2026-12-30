"""EIP-7 DELEGATECALL simulator in pure Python.

DELEGATECALL (opcode 0xf4, Homestead) runs another contract's *code* in the
caller's context: the callee's code executes against the caller's storage,
with the original msg.sender and msg.value preserved, and no ETH moved.
That one opcode is what makes upgradeable proxies possible -- and what makes
storage-layout collisions between a proxy and its logic contract dangerous.

This module models execution frames explicitly so the three call flavours
can be compared side by side:

    CALL         code + storage of target, msg.sender = caller,
                 msg.value = amount sent (ETH actually moves)
    CALLCODE     code of target, storage of caller, msg.sender = caller,
                 msg.value = amount specified (no ETH moves)
    DELEGATECALL code of target, storage of caller,
                 msg.sender / msg.value inherited from the parent frame,
                 no ETH moves

Run ``python3 eip7.py`` for a demo, or ``python3 -m doctest eip7.py`` for
the test suite.  Zero dependencies.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field

__all__ = [
    "OPCODE",
    "FORKS",
    "InvalidOpcode",
    "CallReverted",
    "Frame",
    "Contract",
    "World",
    "available_in",
    "delegatecall_gas",
    "call_gas",
    "context_for",
    "make_counter_logic",
    "make_owner_logic",
]

OPCODE = 0xF4  # DELEGATECALL

# Forks in activation order; DELEGATECALL arrived with Homestead.
FORKS = [
    "frontier",
    "homestead",
    "tangerine-whistle",
    "spurious-dragon",
    "byzantium",
    "constantinople",
    "istanbul",
    "berlin",
    "london",
    "shanghai",
    "cancun",
]


class InvalidOpcode(Exception):
    """Raised when DELEGATECALL is used before Homestead."""


class CallReverted(Exception):
    """Raised when the executed code reverts; its storage writes roll back."""


def available_in(fork: str) -> bool:
    """Whether DELEGATECALL exists in ``fork`` (Homestead onwards).

    >>> available_in("frontier")
    False
    >>> available_in("homestead")
    True
    >>> available_in("cancun")
    True
    """
    if fork not in FORKS:
        raise ValueError(f"unknown fork: {fork!r}")
    return FORKS.index(fork) >= FORKS.index("homestead")


def delegatecall_gas(cold: bool = False, fork: str = "cancun") -> int:
    """Base gas of DELEGATECALL: 40 originally, 700 after EIP-150 repricing,
    then 2600 cold / 100 warm under EIP-2929 (Berlin).  Unlike CALL it never
    pays the 9000 value-transfer or 25000 new-account surcharges, because no
    ETH moves and no account is created.

    >>> delegatecall_gas(fork="homestead")
    40
    >>> delegatecall_gas(fork="tangerine-whistle")
    700
    >>> delegatecall_gas(cold=True)
    2600
    >>> delegatecall_gas(cold=False)
    100
    """
    if not available_in(fork):
        raise InvalidOpcode(f"DELEGATECALL does not exist in {fork}")
    if FORKS.index(fork) < FORKS.index("tangerine-whistle"):
        return 40
    if FORKS.index(fork) < FORKS.index("berlin"):
        return 700
    return 2600 if cold else 100


def call_gas(cold: bool = False, value: int = 0, new_account: bool = False) -> int:
    """Modern (Berlin+) CALL gas, for contrast with DELEGATECALL.

    >>> call_gas()
    100
    >>> call_gas(cold=True, value=1)
    11600
    >>> call_gas(cold=True, value=1, new_account=True)
    36600
    >>> call_gas(cold=True, value=1) - delegatecall_gas(cold=True)
    9000
    """
    gas = 2600 if cold else 100
    if value:
        gas += 9000
        if new_account:
            gas += 25000
    return gas


@dataclass(frozen=True)
class Frame:
    """One execution frame: whose code runs, on whose storage, seen by whom.

    ``code_address`` supplies the code, ``storage_address`` supplies the
    storage (and is ``address(this)``), and ``sender`` / ``value`` are what
    the code sees as msg.sender / msg.value.
    """

    sender: str
    value: int
    code_address: str
    storage_address: str

    @property
    def address_this(self) -> str:
        """address(this) is always the storage owner, never the code owner."""
        return self.storage_address


def context_for(call_type: str, parent: Frame, target: str, value: int = 0) -> Frame:
    """The child frame each call flavour creates from ``parent``.

    >>> parent = Frame(sender="alice", value=5, code_address="proxy",
    ...                storage_address="proxy")
    >>> context_for("call", parent, "logic", value=2)
    Frame(sender='proxy', value=2, code_address='logic', storage_address='logic')
    >>> context_for("callcode", parent, "logic", value=2)
    Frame(sender='proxy', value=2, code_address='logic', storage_address='proxy')
    >>> context_for("delegatecall", parent, "logic")
    Frame(sender='alice', value=5, code_address='logic', storage_address='proxy')
    """
    if call_type == "call":
        return Frame(parent.storage_address, value, target, target)
    if call_type == "callcode":
        return Frame(parent.storage_address, value, target, parent.storage_address)
    if call_type == "delegatecall":
        # value argument is ignored by the EVM: both sender and value are
        # inherited from the parent frame unchanged.
        return Frame(parent.sender, parent.value, target, parent.storage_address)
    raise ValueError(f"unknown call type: {call_type!r}")


@dataclass
class Contract:
    """A deployed contract: code (named functions) plus its own storage.

    Functions receive ``(world, frame, *args)`` and read/write storage via
    ``world.storage(frame)`` -- which is the *frame's* storage, so the same
    code touches different state under CALL vs DELEGATECALL.
    """

    address: str
    functions: dict = field(default_factory=dict)
    storage: dict = field(default_factory=dict)
    balance: int = 0


class World:
    """A tiny chain state: contracts by address, with the three call types.

    >>> world = World()
    >>> world.deploy(make_counter_logic("logic"))
    >>> world.deploy(Contract("proxy", balance=10))
    >>> sorted(world.contracts)
    ['logic', 'proxy']
    """

    def __init__(self, fork: str = "cancun"):
        if fork not in FORKS:
            raise ValueError(f"unknown fork: {fork!r}")
        self.fork = fork
        self.contracts: dict[str, Contract] = {}

    def deploy(self, contract: Contract) -> None:
        if contract.address in self.contracts:
            raise ValueError(f"address already taken: {contract.address!r}")
        self.contracts[contract.address] = contract

    def storage(self, frame: Frame) -> dict:
        """The storage dict ``frame``'s code actually reads and writes."""
        return self.contracts[frame.storage_address].storage

    def balance_of(self, address: str) -> int:
        return self.contracts[address].balance

    # -- internal execution -------------------------------------------------
    def _execute(self, frame: Frame, function: str, args: tuple):
        code = self.contracts[frame.code_address]
        if function not in code.functions:
            raise CallReverted(f"{frame.code_address} has no function {function!r}")
        owner = self.contracts[frame.storage_address]
        snapshot = copy.deepcopy(owner.storage)
        try:
            return code.functions[function](self, frame, *args)
        except CallReverted:
            owner.storage = snapshot  # writes in a reverted frame roll back
            raise

    # -- the three call flavours --------------------------------------------
    def call(self, sender: str, to: str, function: str, *args, value: int = 0):
        """Top-level CALL from an externally owned account.

        >>> world = World()
        >>> world.deploy(make_counter_logic("logic"))
        >>> world.call("alice", "logic", "increment")
        1
        >>> world.call("alice", "logic", "increment")
        2
        >>> world.contracts["logic"].storage
        {0: 2}
        """
        if value:
            if sender in self.contracts:
                payer = self.contracts[sender]
                if payer.balance < value:
                    raise CallReverted("insufficient balance")
                payer.balance -= value
            self.contracts[to].balance += value
        frame = Frame(sender, value, to, to)
        return self._execute(frame, function, args)

    def delegatecall(self, parent: Frame, to: str, function: str, *args):
        """DELEGATECALL from within ``parent``: code of ``to``, everything
        else (storage, sender, value) inherited.  No ETH moves.

        >>> world = World()
        >>> world.deploy(make_counter_logic("logic"))
        >>> world.deploy(Contract("proxy", balance=10))
        >>> parent = Frame("alice", 7, "proxy", "proxy")
        >>> world.delegatecall(parent, "logic", "increment")
        1
        >>> world.contracts["proxy"].storage   # proxy's storage changed
        {0: 1}
        >>> world.contracts["logic"].storage   # logic's storage untouched
        {}
        >>> world.balance_of("proxy")           # and no ETH moved
        10
        """
        if not available_in(self.fork):
            raise InvalidOpcode(f"DELEGATECALL does not exist in {self.fork}")
        return self._execute(context_for("delegatecall", parent, to), function, args)

    def proxy_call(self, sender: str, proxy: str, logic: str, function: str,
                   *args, value: int = 0):
        """The upgradeable-proxy pattern: user CALLs the proxy (paying it),
        the proxy DELEGATECALLs the logic contract.

        >>> world = World()
        >>> world.deploy(make_counter_logic("logic-v1"))
        >>> world.deploy(Contract("proxy"))
        >>> world.proxy_call("alice", "proxy", "logic-v1", "increment", value=3)
        1
        >>> world.proxy_call("bob", "proxy", "logic-v1", "whoami")
        ('bob', 0, 'proxy', 'logic-v1')
        >>> world.balance_of("proxy"), world.balance_of("logic-v1")
        (3, 0)
        """
        if value:
            self.contracts[proxy].balance += value
        parent = Frame(sender, value, proxy, proxy)
        return self.delegatecall(parent, logic, function, *args)


def make_counter_logic(address: str) -> Contract:
    """A logic contract: counter in slot 0, plus a context reporter.

    >>> world = World()
    >>> world.deploy(make_counter_logic("logic"))
    >>> world.call("alice", "logic", "whoami", value=4)
    ('alice', 4, 'logic', 'logic')
    """

    def increment(world: World, frame: Frame):
        storage = world.storage(frame)
        storage[0] = storage.get(0, 0) + 1
        return storage[0]

    def whoami(world: World, frame: Frame):
        # (msg.sender, msg.value, address(this), code being executed)
        return (frame.sender, frame.value, frame.address_this, frame.code_address)

    def fail_after_write(world: World, frame: Frame):
        world.storage(frame)[0] = 999
        raise CallReverted("boom")

    return Contract(address, {"increment": increment, "whoami": whoami,
                              "fail_after_write": fail_after_write})


def make_owner_logic(address: str) -> Contract:
    """Logic that treats slot 0 as its owner -- dangerous behind a proxy
    whose slot 0 holds something else (the classic storage collision).

    >>> world = World()
    >>> world.deploy(make_owner_logic("logic"))
    >>> world.deploy(Contract("proxy", storage={0: "implementation-v1"}))
    >>> world.proxy_call("mallory", "proxy", "logic", "set_owner", "mallory")
    'mallory'
    >>> world.contracts["proxy"].storage[0]  # implementation pointer clobbered
    'mallory'
    """

    def set_owner(world: World, frame: Frame, new_owner: str):
        world.storage(frame)[0] = new_owner
        return new_owner

    def owner(world: World, frame: Frame):
        return world.storage(frame).get(0)

    return Contract(address, {"set_owner": set_owner, "owner": owner})


def _demo() -> None:
    world = World()
    world.deploy(make_counter_logic("logic-v1"))
    world.deploy(make_counter_logic("logic-v2"))
    world.deploy(Contract("proxy"))

    print("alice increments through the proxy (logic-v1):",
          world.proxy_call("alice", "proxy", "logic-v1", "increment", value=3))
    print("context the logic code sees:",
          world.proxy_call("alice", "proxy", "logic-v1", "whoami"))
    print("proxy storage:", world.contracts["proxy"].storage,
          "| logic storage:", world.contracts["logic-v1"].storage)
    print("upgrade: same proxy, new logic; state survives:",
          world.proxy_call("bob", "proxy", "logic-v2", "increment"))
    try:
        world.proxy_call("alice", "proxy", "logic-v2", "fail_after_write")
    except CallReverted as exc:
        print("reverted call rolled back, counter still",
              world.contracts["proxy"].storage[0], f"({exc})")
    print("gas: DELEGATECALL cold =", delegatecall_gas(cold=True),
          "vs CALL cold with value =", call_gas(cold=True, value=1))


if __name__ == "__main__":
    _demo()
