use serde::{Deserialize, Deserializer, Serialize};
use std::collections::BTreeMap;

pub const VERSION: u64 = 1;

#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum Request {
    Transaction {
        version: u64,
        fork: String,
        input: Box<Transaction>,
    },
    Sequence {
        version: u64,
        fork: String,
        input: Sequence,
    },
    L1Fee {
        version: u64,
        fork: String,
        input: Fee,
    },
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Sequence {
    pub chain_id: u64,
    pub block: Block,
    pub transactions: Vec<Tx>,
    pub pre_state: World,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Transaction {
    pub chain_id: u64,
    pub block: Block,
    pub tx: Tx,
    pub pre_state: World,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Block {
    pub number: u64,
    pub timestamp: u64,
    pub gas_limit: u64,
    pub base_fee: u64,
    pub beneficiary: String,
    pub difficulty: String,
    #[serde(deserialize_with = "nullable")]
    pub prevrandao: Option<String>,
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TxType {
    Legacy,
    AccessList,
    DynamicFee,
    SetCode,
    L1Message,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Tx {
    #[serde(rename = "type")]
    pub tx_type: TxType,
    pub caller: String,
    #[serde(deserialize_with = "nullable")]
    pub to: Option<String>,
    pub nonce: u64,
    #[serde(deserialize_with = "nullable")]
    pub chain_id: Option<u64>,
    pub gas_limit: u64,
    pub gas_price: String,
    #[serde(deserialize_with = "nullable")]
    pub priority_fee: Option<String>,
    pub value: String,
    pub data: String,
    pub access_list: Vec<Access>,
    pub authorizations: Vec<Auth>,
    #[serde(deserialize_with = "nullable")]
    pub rlp: Option<String>,
    #[serde(deserialize_with = "nullable")]
    pub compression_ratio: Option<String>,
    #[serde(deserialize_with = "nullable")]
    pub compressed_size: Option<usize>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Access {
    pub address: String,
    pub slots: Vec<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Auth {
    pub chain_id: String,
    pub delegate: String,
    pub nonce: u64,
    #[serde(deserialize_with = "nullable")]
    pub authority: Option<String>,
}

pub type World = BTreeMap<String, Account>;

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Account {
    pub balance: String,
    pub nonce: u64,
    pub code: String,
    pub storage: BTreeMap<String, String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Fee {
    pub rlp: String,
    #[serde(deserialize_with = "nullable")]
    pub compression_ratio: Option<String>,
    #[serde(deserialize_with = "nullable")]
    pub compressed_size: Option<usize>,
    pub oracle_storage: BTreeMap<String, String>,
}

fn nullable<'de, D, T>(deserializer: D) -> std::result::Result<Option<T>, D::Error>
where
    D: Deserializer<'de>,
    T: Deserialize<'de>,
{
    Option::deserialize(deserializer)
}
