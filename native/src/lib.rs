//! Validate historical arguments without rewriting the caller's serialized text.
use pyo3::exceptions::PyUnicodeEncodeError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};
use serde_json::Value;

/// Return false for a non-object; raise ValueError for invalid JSON.
#[pyfunction]
fn validate_object(text: &Bound<'_, PyString>) -> PyResult<bool> {
    let py = text.py();
    match text.to_str() {
        Ok(raw) => {
            if let Ok(value) = serde_json::from_str::<Value>(raw) {
                return Ok(value.is_object());
            }
        }
        Err(err) if err.is_instance_of::<PyUnicodeEncodeError>(py) => {}
        Err(err) => return Err(err),
    }
    // A serde rejection alone cannot distinguish malformed JSON from CPython
    // integers, isolated surrogates or nesting beyond serde's recursion limit.
    // Keep the host's integer limit, duplicate-key and finite-number rules.
    let json = py.import("json")?;
    let value = json.call_method1("loads", (text,))?;
    let options = PyDict::new(py);
    options.set_item("allow_nan", false)?;
    json.call_method("dumps", (&value,), Some(&options))?;
    Ok(value.is_instance_of::<PyDict>())
}

#[pymodule]
fn _seatmux_history_kernel(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(validate_object, m)?)
}
