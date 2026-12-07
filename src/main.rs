mod protocol;
mod reference;

use std::{error::Error, io};

fn main() -> Result<(), Box<dyn Error>> {
    let request = serde_json::from_reader(io::stdin().lock())?;
    let response = reference::execute(request)?;
    serde_json::to_writer(io::stdout().lock(), &response)?;
    Ok(())
}
