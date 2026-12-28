import asyncio

from cgd.protocol import GpuView

QUERY = ("--query-gpu=memory.used,memory.total,utilization.gpu", "--format=csv,noheader,nounits")


async def read_gpu() -> GpuView | None:
    """The first NVIDIA GPU, or None if there is none or it cannot be read."""
    try:
        async with asyncio.timeout(3):
            process = await asyncio.create_subprocess_exec(
                "nvidia-smi",
                *QUERY,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            output, _ = await process.communicate()
        used, total, utilisation = (int(v) for v in output.decode().splitlines()[0].split(","))
    except (OSError, TimeoutError, ValueError, IndexError):
        return None
    return GpuView(used_mib=used, total_mib=total, utilisation=utilisation)
