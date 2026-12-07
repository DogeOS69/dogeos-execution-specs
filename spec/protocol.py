"""Strict v1 wire validation shared by fixture, candidate and result readers."""

import json
import re


class SpecError(ValueError):
    """Invalid suite, protocol message, or adapter result."""


VERSION = 1
FORKS = (
    "shanghai", "bernoulli", "curie", "darwin", "euclid", "feynman",
    "galileo", "tsuki", "tsukiV2",
)
TX_TYPES = ("legacy", "access_list", "dynamic_fee", "set_code", "l1_message")
HALTS = frozenset("""
    out_of_gas memory_limit memory_out_of_gas precompile_out_of_gas invalid_operand
    sstore_sentry opcode_not_found invalid_fe_opcode invalid_jump not_activated
    stack_underflow stack_overflow out_of_offset create_collision precompile_error
    nonce_overflow create_code_limit create_code_prefix initcode_limit overflow_payment
    static_state_change static_call_with_value out_of_funds call_too_deep
""".split())


def decode(raw, location):
    def pairs(items):
        result = {}
        for key, item in items:
            if key in result:
                raise SpecError(f"duplicate JSON key {key!r}")
            result[key] = item
        return result

    def bad_constant(value):
        raise SpecError(f"invalid JSON constant {value}")

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=bad_constant)
    except (ValueError, RecursionError) as error:
        raise SpecError(f"{location}: {error}") from error


def shape(obj, fields, at):
    if type(obj) is not dict:
        raise SpecError(f"{at}: expected an object")
    missing = set(fields) - obj.keys()
    extra = obj.keys() - set(fields)
    if missing or extra:
        raise SpecError(f"{at}: missing fields {sorted(missing)}, unknown fields {sorted(extra)}")
    for key, validator in fields.items():
        validator(obj[key], f"{at}.{key}")


def array(value, at):
    if type(value) is not list:
        raise SpecError(f"{at}: expected an array")


def items(validator):
    def validate(value, at):
        array(value, at)
        for index, entry in enumerate(value):
            validator(entry, f"{at}[{index}]")

    return validate


def nullable(validator):
    def validate(value, at):
        if value is not None:
            validator(value, at)

    return validate


def uint(bits):
    def validate(value, at):
        if type(value) is not int or not 0 <= value < 2**bits:
            raise SpecError(f"{at}: expected a uint{bits} integer")

    return validate


def decimal(bits):
    def validate(value, at):
        if (not isinstance(value, str) or len(value) > len(str(2**bits - 1))
                or not re.fullmatch(r"0|[1-9][0-9]*", value) or int(value) >= 2**bits):
            raise SpecError(f"{at}: expected a canonical uint{bits} decimal string")

    return validate


def hex_string(length=None):
    pattern = re.compile(r"0x(?:[0-9a-f]{2})*" if length is None else rf"0x[0-9a-f]{{{2 * length}}}")

    def validate(value, at):
        if not isinstance(value, str) or not pattern.fullmatch(value):
            size = "" if length is None else f"{length}-byte "
            raise SpecError(f"{at}: expected {size}lowercase 0x-prefixed hex")

    return validate


def choice(values):
    def validate(value, at):
        if not isinstance(value, str) or value not in values:
            raise SpecError(f"{at}: unknown or unsupported value {value!r}")

    return validate


def must_be_null(value, at):
    if value is not None:
        raise SpecError(f"{at}: expected null")


def version(value, at):
    if type(value) is not int or value != VERSION:
        raise SpecError(f"{at}: unsupported version {value!r}")


u64 = uint(64)
u128 = decimal(128)
u256 = decimal(256)
address = hex_string(20)
word = hex_string(32)
byte_string = hex_string()


def storage(value, at):
    if type(value) is not dict:
        raise SpecError(f"{at}: expected a storage map")
    for key, slot in value.items():
        word(key, f"{at} key")
        u256(slot, f"{at}[{key}]")
        if slot == "0":
            raise SpecError(f"{at}[{key}]: zero slots must be omitted")


def world(value, at):
    if type(value) is not dict:
        raise SpecError(f"{at}: expected an account map")
    for key, account in value.items():
        address(key, f"{at} key")
        shape(account, {"balance": u256, "nonce": u64, "code": byte_string,
                        "storage": storage}, f"{at}[{key}]")


def block(value, at):
    shape(value, {"number": u64, "timestamp": u64, "gas_limit": u64, "base_fee": u64,
                  "beneficiary": address, "difficulty": u256, "prevrandao": nullable(word)}, at)


def access(value, at):
    shape(value, {"address": address, "slots": items(word)}, at)


def authorization(value, at):
    shape(value, {"chain_id": u256, "delegate": address, "nonce": u64,
                  "authority": nullable(address)}, at)


def tx(value, at):
    shape(value, {
        "type": choice(TX_TYPES), "caller": address, "to": nullable(address), "nonce": u64,
        "chain_id": nullable(u64), "gas_limit": u64, "gas_price": u128,
        "priority_fee": nullable(u128), "value": u256, "data": byte_string,
        "access_list": items(access), "authorizations": items(authorization),
        "rlp": nullable(byte_string), "compression_ratio": nullable(u256),
        "compressed_size": nullable(u64),
    }, at)
    if value["type"] in ("dynamic_fee", "set_code") and value["priority_fee"] is None:
        raise SpecError(f"{at}: dynamic_fee and set_code require priority_fee")
    if value["type"] == "set_code" and value["to"] is None:
        raise SpecError(f"{at}: set_code requires a call destination")
    if value["type"] != "set_code" and value["authorizations"]:
        raise SpecError(f"{at}: authorizations require set_code")
    if value["type"] == "legacy" and value["access_list"]:
        raise SpecError(f"{at}: legacy transactions do not carry an access list")


def tx_sequence(value, at):
    items(tx)(value, at)
    if len(value) < 2:
        raise SpecError(f"{at}: expected at least two transactions")


def request(value, at):
    if type(value) is not dict:
        raise SpecError(f"{at}: expected a request object")
    kind = value.get("kind")
    if kind == "l1_fee":
        fields = {"rlp": byte_string, "compression_ratio": nullable(u256),
                  "compressed_size": nullable(u64), "oracle_storage": storage}
    elif kind in ("transaction", "sequence"):
        fields = {"chain_id": u64, "block": block, "pre_state": world}
        fields.update({"tx": tx} if kind == "transaction" else {"transactions": tx_sequence})
    else:
        raise SpecError(f"{at}.kind: unsupported execution kind {kind!r}")
    shape(value, {"version": version, "fork": choice(FORKS), "kind": choice((kind,)),
                  "input": lambda val, pos: shape(val, fields, pos)}, at)


def gas(value, at):
    shape(value, {key: u64 for key in ("used", "spent", "refund", "intrinsic", "floor")}, at)


def log(value, at):
    shape(value, {"address": address, "topics": items(word), "data": byte_string}, at)
    if len(value["topics"]) > 4:
        raise SpecError(f"{at}.topics: EVM logs can have at most four topics")


TX_ERRORS = {
    "insufficient_funds": {"required": u256, "balance": u256},
    "intrinsic_gas_limit": {"intrinsic": u64, "gas_limit": u64},
    "floor_gas_limit": {"floor": u64, "gas_limit": u64},
    "tx_gas_cap": {"cap": u64, "gas_limit": u64},
    "nonce_too_high": {"tx": u64, "state": u64},
    "nonce_too_low": {"tx": u64, "state": u64},
}
TX_ERRORS.update(dict.fromkeys("""
    priority_fee_over_max gas_price_below_base_fee block_gas_limit caller_has_code
    overflow_payment nonce_overflow initcode_limit invalid_chain_id missing_chain_id
    empty_authorizations set_code_not_supported missing_prevrandao missing_excess_blob_gas
    missing_rlp
""".split(), {}))
FEE_ERRORS = {
    "missing_oracle_value": {}, "missing_compression_ratio": {}, "missing_compressed_size": {},
    "invalid_compression_ratio": {"ratio": u256},
    "invalid_compressed_size": {"compressed_size": u64, "tx_size": u64},
}


def error_fields(value, errors, at):
    choice(errors)(value["reason"], f"{at}.reason")
    shape(value["error_data"], errors[value["reason"]], f"{at}.error_data")


def tx_result(value, at):
    shape(value, {
        "status": choice(("success", "revert", "halt", "error")),
        "reason": nullable(choice(HALTS | TX_ERRORS.keys())), "error_data": lambda _, __: None,
        "gas": nullable(gas), "output": nullable(byte_string), "created_address": nullable(address),
        "logs": items(log), "state": world,
    }, at)
    status = value["status"]
    if status == "error":
        error_fields(value, TX_ERRORS, at)
        must_be_null(value["gas"], f"{at}.gas")
    else:
        must_be_null(value["error_data"], f"{at}.error_data")
        gas(value["gas"], f"{at}.gas")
        (choice(HALTS) if status == "halt" else must_be_null)(value["reason"], f"{at}.reason")
    (byte_string if status in ("success", "revert") else must_be_null)(value["output"], f"{at}.output")
    if status != "success":
        must_be_null(value["created_address"], f"{at}.created_address")
        if value["logs"]:
            raise SpecError(f"{at}.logs: only committed receipt logs are valid")


def fee_result(value, at):
    shape(value, {"status": choice(("success", "error")), "fee": nullable(u256),
                  "reason": nullable(choice(FEE_ERRORS)), "error_data": lambda _, __: None}, at)
    if value["status"] == "error":
        error_fields(value, FEE_ERRORS, at)
        must_be_null(value["fee"], f"{at}.fee")
    else:
        u256(value["fee"], f"{at}.fee")
        must_be_null(value["reason"], f"{at}.reason")
        must_be_null(value["error_data"], f"{at}.error_data")


def result(value, for_request, at):
    kind = for_request["kind"]
    if kind == "sequence":
        shape(value, {"steps": items(tx_result)}, at)
        if len(value["steps"]) != len(for_request["input"]["transactions"]):
            raise SpecError(f"{at}.steps: result count must match transaction count")
    else:
        (tx_result if kind == "transaction" else fee_result)(value, at)


def response(value, for_request, at):
    shape(value, {"version": version,
                  "result": lambda val, pos: result(val, for_request, pos)}, at)
