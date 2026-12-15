//! 只确认可直接接受的历史参数，原始字符串和授权检查始终留在调用方。
use pyo3::prelude::*;
use pyo3::types::PyString;
use serde_json::Value;

#[pyfunction]
fn valid_object(text: &Bound<'_, PyString>) -> bool {
    // 超范围数字、代理码点、深嵌套与无效输入交给 Python 区分，不改变原错误分类。
    let Ok(raw) = text.to_str() else {
        return false;
    };
    matches!(serde_json::from_str::<Value>(raw), Ok(Value::Object(_)))
}

#[pymodule]
fn seatmux_history_kernel(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(valid_object, m)?)
}
