use crate::protocol::{self as wire, Request, VERSION};
use alloy_evm::revm::{
    Context, ExecuteCommitEvm, ExecuteEvm,
    bytecode::Bytecode,
    context::{
        BlockEnv, CfgEnv, ContextTr, TransactionType, TxEnv,
        result::{
            EVMError, ExecutionResult, HaltReason, InvalidHeader, InvalidTransaction, OutOfGasError,
        },
        transaction::{
            AccessList, AccessListItem, Authorization, RecoveredAuthority, RecoveredAuthorization,
        },
    },
    database::{AccountState, InMemoryDB},
    primitives::{Address, B256, Bytes, TxKind, U256, hex},
    state::AccountInfo,
};
use revm_scroll::{
    ScrollEvm, ScrollSpecId, ScrollTransaction,
    builder::{DefaultScrollContext, ScrollBuilder, ScrollCfgExt, ScrollContext},
    l1block::{L1_GAS_PRICE_ORACLE_ADDRESS, L1BlockInfo, L1FeeError},
};
use serde_json::{Value, json};
use std::{collections::BTreeMap, error::Error, str::FromStr};

type Result<T> = std::result::Result<T, Box<dyn Error>>;
type Evm = ScrollEvm<ScrollContext<InMemoryDB>, ()>;

pub fn execute(request: Request) -> Result<Value> {
    let (version, fork) = match &request {
        Request::Transaction { version, fork, .. }
        | Request::Sequence { version, fork, .. }
        | Request::L1Fee { version, fork, .. } => (*version, fork),
    };
    if version != VERSION {
        return Err(format!("unsupported protocol version {version}").into());
    }
    // Shanghai's protocol spelling is lowercase, regardless of upstream aliases.
    let spec = if fork == "shanghai" {
        ScrollSpecId::SHANGHAI
    } else {
        ScrollSpecId::from_str(fork).map_err(|_| format!("unknown fork {fork}"))?
    };
    if fork != "shanghai" && spec == ScrollSpecId::SHANGHAI {
        return Err(format!("unknown fork {fork}").into());
    }

    let result = match request {
        Request::Transaction { input, .. } => {
            let mut evm = build_evm(spec, input.chain_id, input.block, input.pre_state)?;
            transact(&mut evm, input.tx)?
        }
        Request::Sequence { input, .. } => {
            if input.transactions.len() < 2 {
                return Err("a sequence needs at least two transactions".into());
            }
            let mut evm = build_evm(spec, input.chain_id, input.block, input.pre_state)?;
            let steps: Result<Vec<_>> = input
                .transactions
                .into_iter()
                .map(|tx| transact(&mut evm, tx))
                .collect();
            json!({"steps": steps?})
        }
        Request::L1Fee { input, .. } => fee(spec, input)?,
    };
    Ok(json!({"version": VERSION, "result": result}))
}

fn build_evm(
    spec: ScrollSpecId,
    chain_id: u64,
    block: wire::Block,
    state: wire::World,
) -> Result<Evm> {
    let mut db = InMemoryDB::default();
    for (addr, account) in state {
        let addr = address(&addr)?;
        let raw = bytes(&account.code)?;
        let code = if raw.len() == 23 && raw.starts_with(&[0xef, 0x01, 0x00]) {
            Bytecode::new_raw_checked(raw)?
        } else {
            Bytecode::new_legacy(raw)
        };
        db.insert_account_info(
            addr,
            AccountInfo::new(
                word(&account.balance)?,
                account.nonce,
                code.hash_slow(),
                code,
            ),
        );
        for (slot, value) in account.storage {
            db.insert_account_storage(addr, U256::from_be_bytes(hash(&slot)?.0), word(&value)?)?;
        }
    }
    let mut cfg = CfgEnv::new_scroll(spec);
    cfg.chain_id = chain_id;
    let env = BlockEnv {
        number: U256::from(block.number),
        timestamp: U256::from(block.timestamp),
        gas_limit: block.gas_limit,
        basefee: block.base_fee,
        beneficiary: address(&block.beneficiary)?,
        difficulty: word(&block.difficulty)?,
        prevrandao: block.prevrandao.as_deref().map(hash).transpose()?,
        ..BlockEnv::default()
    };
    Ok(Context::scroll()
        .with_cfg(cfg)
        .with_block(env)
        .with_db(db)
        .build_scroll())
}

fn transact(evm: &mut Evm, tx: wire::Tx) -> Result<Value> {
    let access_list = tx
        .access_list
        .into_iter()
        .map(|entry| {
            Ok(AccessListItem {
                address: address(&entry.address)?,
                storage_keys: entry
                    .slots
                    .iter()
                    .map(|slot| hash(slot))
                    .collect::<Result<_>>()?,
            })
        })
        .collect::<Result<_>>()?;
    let authorizations = tx
        .authorizations
        .into_iter()
        .map(|auth| {
            let authority = match auth.authority.as_deref() {
                Some(addr) => RecoveredAuthority::Valid(address(addr)?),
                None => RecoveredAuthority::Invalid,
            };
            Ok(RecoveredAuthorization::new_unchecked(
                Authorization {
                    chain_id: word(&auth.chain_id)?,
                    address: address(&auth.delegate)?,
                    nonce: auth.nonce,
                },
                authority,
            ))
        })
        .collect::<Result<_>>()?;
    let mut base = TxEnv {
        tx_type: match tx.tx_type {
            wire::TxType::Legacy => TransactionType::Legacy as u8,
            wire::TxType::AccessList => TransactionType::Eip2930 as u8,
            wire::TxType::DynamicFee => TransactionType::Eip1559 as u8,
            wire::TxType::SetCode => TransactionType::Eip7702 as u8,
            wire::TxType::L1Message => 0x7e,
        },
        caller: address(&tx.caller)?,
        kind: match tx.to.as_deref() {
            Some(addr) => TxKind::Call(address(addr)?),
            None => TxKind::Create,
        },
        nonce: tx.nonce,
        chain_id: tx.chain_id,
        gas_limit: tx.gas_limit,
        gas_price: word(&tx.gas_price)?.try_into()?,
        gas_priority_fee: tx
            .priority_fee
            .as_deref()
            .map(|price| -> Result<u128> { Ok(word(price)?.try_into()?) })
            .transpose()?,
        value: word(&tx.value)?,
        data: bytes(&tx.data)?,
        access_list: AccessList(access_list),
        ..TxEnv::default()
    };
    base.set_recovered_authorization(authorizations);
    let input = ScrollTransaction::new(
        base,
        tx.rlp.as_deref().map(bytes).transpose()?,
        tx.compression_ratio.as_deref().map(word).transpose()?,
        tx.compressed_size,
    );
    let mut response = match evm.transact(input) {
        Ok(mut outcome) => {
            // CacheDB does not clear touched empty accounts. The state backend does this
            // after EIP-161, which is active on every supported DogeOS fork.
            for account in outcome.state.values_mut() {
                if account.is_touched() && account.is_empty() && !account.is_created() {
                    account.mark_selfdestruct();
                }
            }
            evm.commit(outcome.state);
            tx_result(outcome.result)
        }
        Err(EVMError::Transaction(error)) => invalid_tx(error)?,
        Err(EVMError::Header(error)) => tx_error(
            match error {
                InvalidHeader::PrevrandaoNotSet => "missing_prevrandao",
                InvalidHeader::ExcessBlobGasNotSet => "missing_excess_blob_gas",
            },
            json!({}),
        ),
        Err(EVMError::Custom(error))
            if error == "[SCROLL] Failed to load transaction rlp_bytes." =>
        {
            tx_error("missing_rlp", json!({}))
        }
        Err(error) => return Err(format!("reference execution failed: {error}").into()),
    };
    response["state"] = serde_json::to_value(world(evm.0.ctx.db()))?;
    Ok(response)
}

fn world(db: &InMemoryDB) -> wire::World {
    db.cache
        .accounts
        .iter()
        .filter_map(|(addr, account)| {
            if account.account_state == AccountState::NotExisting {
                return None;
            }
            let info = &account.info;
            let storage: BTreeMap<_, _> = account
                .storage
                .iter()
                .filter(|(_, value)| !value.is_zero())
                .map(|(slot, value)| (format!("0x{slot:064x}"), value.to_string()))
                .collect();
            let code = db
                .cache
                .contracts
                .get(&info.code_hash)
                .map(|bytecode| bytecode.original_bytes())
                .unwrap_or_default();
            Some((
                hex::encode_prefixed(addr),
                wire::Account {
                    balance: info.balance.to_string(),
                    nonce: info.nonce,
                    code: hex::encode_prefixed(code),
                    storage,
                },
            ))
        })
        .collect()
}

fn tx_result(result: ExecutionResult) -> Value {
    let (status, reason) = match &result {
        ExecutionResult::Success { .. } => ("success", Value::Null),
        ExecutionResult::Revert { .. } => ("revert", Value::Null),
        ExecutionResult::Halt { reason, .. } => ("halt", json!(halt_reason(reason))),
    };
    let gas = result.gas();
    let logs = if result.is_success() {
        result.logs().iter().map(|log| {
            json!({
                "address": hex::encode_prefixed(log.address),
                "topics": log.data.topics().iter().map(hex::encode_prefixed).collect::<Vec<_>>(),
                "data": hex::encode_prefixed(&log.data.data),
            })
        }).collect()
    } else {
        Vec::<Value>::new()
    };

    json!({
        "status": status, "reason": reason, "error_data": null,
        "gas": {"used": gas.used(), "spent": gas.spent(), "refund": gas.final_refunded(),
                "intrinsic": gas.intrinsic_gas(), "floor": gas.floor_gas()},
        "output": result.output().map(hex::encode_prefixed),
        "created_address": result.created_address().map(hex::encode_prefixed),
        "logs": logs,
    })
}

fn halt_reason(reason: &HaltReason) -> &'static str {
    match reason {
        HaltReason::OutOfGas(error) => match error {
            OutOfGasError::Basic => "out_of_gas",
            OutOfGasError::MemoryLimit => "memory_limit",
            OutOfGasError::Memory => "memory_out_of_gas",
            OutOfGasError::Precompile => "precompile_out_of_gas",
            OutOfGasError::InvalidOperand => "invalid_operand",
            OutOfGasError::ReentrancySentry => "sstore_sentry",
        },
        HaltReason::OpcodeNotFound => "opcode_not_found",
        HaltReason::InvalidFEOpcode => "invalid_fe_opcode",
        HaltReason::InvalidJump => "invalid_jump",
        HaltReason::NotActivated => "not_activated",
        HaltReason::StackUnderflow => "stack_underflow",
        HaltReason::StackOverflow => "stack_overflow",
        HaltReason::OutOfOffset => "out_of_offset",
        HaltReason::CreateCollision => "create_collision",
        HaltReason::PrecompileError | HaltReason::PrecompileErrorWithContext(_) => {
            "precompile_error"
        }
        HaltReason::NonceOverflow => "nonce_overflow",
        HaltReason::CreateContractSizeLimit => "create_code_limit",
        HaltReason::CreateContractStartingWithEF => "create_code_prefix",
        HaltReason::CreateInitCodeSizeLimit => "initcode_limit",
        HaltReason::OverflowPayment => "overflow_payment",
        HaltReason::StateChangeDuringStaticCall => "static_state_change",
        HaltReason::CallNotAllowedInsideStatic => "static_call_with_value",
        HaltReason::OutOfFunds => "out_of_funds",
        HaltReason::CallTooDeep => "call_too_deep",
    }
}

fn invalid_tx(error: InvalidTransaction) -> Result<Value> {
    use InvalidTransaction::*;
    let (reason, data) = match error {
        LackOfFundForMaxFee { fee, balance } => (
            "insufficient_funds",
            json!({"required": fee.to_string(), "balance": balance.to_string()}),
        ),
        CallGasCostMoreThanGasLimit {
            initial_gas,
            gas_limit,
        } => (
            "intrinsic_gas_limit",
            json!({"intrinsic": initial_gas, "gas_limit": gas_limit}),
        ),
        GasFloorMoreThanGasLimit {
            gas_floor,
            gas_limit,
        } => (
            "floor_gas_limit",
            json!({"floor": gas_floor, "gas_limit": gas_limit}),
        ),
        TxGasLimitGreaterThanCap { gas_limit, cap } => {
            ("tx_gas_cap", json!({"cap": cap, "gas_limit": gas_limit}))
        }
        NonceTooHigh { tx, state } => ("nonce_too_high", json!({"tx": tx, "state": state})),
        NonceTooLow { tx, state } => ("nonce_too_low", json!({"tx": tx, "state": state})),
        PriorityFeeGreaterThanMaxFee => ("priority_fee_over_max", json!({})),
        GasPriceLessThanBasefee => ("gas_price_below_base_fee", json!({})),
        CallerGasLimitMoreThanBlock => ("block_gas_limit", json!({})),
        RejectCallerWithCode => ("caller_has_code", json!({})),
        OverflowPaymentInTransaction => ("overflow_payment", json!({})),
        NonceOverflowInTransaction => ("nonce_overflow", json!({})),
        CreateInitCodeSizeLimit => ("initcode_limit", json!({})),
        InvalidChainId => ("invalid_chain_id", json!({})),
        MissingChainId => ("missing_chain_id", json!({})),
        EmptyAuthorizationList => ("empty_authorizations", json!({})),
        Eip7702NotSupported => ("set_code_not_supported", json!({})),
        _ => return Err(format!("unsupported transaction error: {error}").into()),
    };
    Ok(tx_error(reason, data))
}

fn tx_error(reason: &str, data: Value) -> Value {
    json!({"status":"error", "reason":reason, "error_data":data, "gas":null,
           "output":null, "created_address":null, "logs":[]})
}

fn fee(spec: ScrollSpecId, input: wire::Fee) -> Result<Value> {
    let mut db = InMemoryDB::default();
    for (slot, value) in input.oracle_storage {
        db.insert_account_storage(
            L1_GAS_PRICE_ORACLE_ADDRESS,
            U256::from_be_bytes(hash(&slot)?.0),
            word(&value)?,
        )?;
    }
    let oracle = L1BlockInfo::try_fetch(&mut db, spec)?;
    let result = oracle.try_calculate_tx_l1_cost(
        &bytes(&input.rlp)?,
        spec,
        input.compression_ratio.as_deref().map(word).transpose()?,
        input.compressed_size,
    );
    Ok(match result {
        Ok(value) => {
            json!({"status":"success", "fee":value.to_string(), "reason":null, "error_data":null})
        }
        Err(error) => {
            let (reason, data) = match error {
                L1FeeError::MissingOracleValue => ("missing_oracle_value", json!({})),
                L1FeeError::MissingCompressionRatio => ("missing_compression_ratio", json!({})),
                L1FeeError::InvalidCompressionRatio(ratio) => (
                    "invalid_compression_ratio",
                    json!({"ratio":ratio.to_string()}),
                ),
                L1FeeError::MissingCompressedSize => ("missing_compressed_size", json!({})),
                L1FeeError::InvalidCompressedSize {
                    compressed_size,
                    tx_size,
                } => (
                    "invalid_compressed_size",
                    json!({"compressed_size":compressed_size, "tx_size":tx_size}),
                ),
            };
            json!({"status":"error", "fee":null, "reason":reason, "error_data":data})
        }
    })
}

fn word(text: &str) -> Result<U256> {
    if (text.starts_with('0') && text != "0")
        || text.is_empty()
        || !text.bytes().all(|byte| byte.is_ascii_digit())
    {
        return Err(format!("invalid decimal word {text:?}").into());
    }
    Ok(U256::from_str_radix(text, 10)?)
}

fn address(text: &str) -> Result<Address> {
    Ok(Address::try_from(bytes(text)?.as_ref())?)
}

fn hash(text: &str) -> Result<B256> {
    Ok(B256::try_from(bytes(text)?.as_ref())?)
}

fn bytes(text: &str) -> Result<Bytes> {
    let digits = text.strip_prefix("0x").ok_or("missing 0x prefix")?;
    if !digits
        .bytes()
        .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
    {
        return Err(format!("invalid lowercase hexadecimal {text:?}").into());
    }
    Ok(hex::decode(digits)?.into())
}
