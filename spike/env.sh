export S=/mnt/Codes/personal_project/opendive/spike
export PIP_CACHE_DIR=$S/cache/pip HF_HOME=$S/cache/hf UV_CACHE_DIR=$S/cache/uv XDG_CACHE_HOME=$S/cache
export CARGO_HOME=$S/cargo CARGO_TARGET_DIR=$S/target RUSTUP_HOME=${RUSTUP_HOME:-$HOME/.rustup}
export PATH=$S/cargo/bin:$HOME/.cargo/bin:$PATH TMPDIR=$S/tmp
export UV_LINK_MODE=copy
