use serde_json::{Value, json};
use std::{
    io::Write,
    process::{Command, Output, Stdio},
};

fn invoke(value: &Value) -> Output {
    let mut child = Command::new(env!("CARGO_BIN_EXE_dogeos-reference"))
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    child
        .stdin
        .take()
        .unwrap()
        .write_all(value.to_string().as_bytes())
        .unwrap();
    child.wait_with_output().unwrap()
}

fn fee_request() -> Value {
    // Two encoded bytes cost 20 gas, plus 64 commit gas. Price is 3 × 2 wei.
    json!({
        "version": 1, "kind": "l1_fee", "fork": "shanghai",
        "input": {
            "rlp": "0x0001", "compression_ratio": null, "compressed_size": null,
            "oracle_storage": {
                format!("0x{:064x}", 1): "3",
                format!("0x{:064x}", 3): "2000000000"
            }
        }
    })
}

#[test]
fn executes_fee_request() {
    let result = invoke(&fee_request());
    assert!(
        result.status.success(),
        "{}",
        String::from_utf8_lossy(&result.stderr)
    );
    let decoded: Value = serde_json::from_slice(&result.stdout).unwrap();
    assert_eq!(
        decoded,
        json!({"version": 1, "result": {
            "status": "success", "fee": "504", "reason": null, "error_data": null
        }})
    );
}

#[test]
fn rejects_unknown_fork_in_direct_protocol() {
    let mut request = fee_request();
    request["fork"] = "latest".into();
    assert!(!invoke(&request).status.success());
}

#[test]
fn rejects_expected_in_direct_protocol() {
    let mut request = fee_request();
    request["expected"] = json!({});
    assert!(!invoke(&request).status.success());
}
