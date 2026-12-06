"""Classify CUDA infrastructure failures separately from individual PDF losses."""


class CudaExtractionError(RuntimeError):
    pass


def cuda_failure(error):
    if isinstance(error, CudaExtractionError):
        return str(error)
    message = str(error).lower()
    if "failed to find c compiler" in message:
        return "CUDA_RUNTIME_DEPENDENCY_MISSING"
    if ("cuda out of memory" in message or "cuda error: out of memory" in message
            or "cublas_status_alloc_failed" in message):
        return "CUDA_OUT_OF_MEMORY"
    if any(marker in message for marker in (
        "cuda_unavailable", "torch not compiled with cuda", "found no nvidia driver", "cuda driver version is insufficient",
        "cuda driver initialization failed", "cuda initialization error", "cuda error: initialization error",
        "cuda-capable device", "no kernel image is available", "cuda unknown error", "device is lost",
    )):
        return "CUDA_UNAVAILABLE"
    return None
