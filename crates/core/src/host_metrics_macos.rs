//! macOS 无 Linux procfs。开发机的 API 和 Agent 通过系统只读计数器采集真实指标。
//! CPU 使用累计时钟，内存可用量按空闲及非活跃页估算，保持公共返回类型不变。
use super::ProcStatSample;
use std::sync::OnceLock;

fn host() -> libc::host_t {
    // 全进程共享一个只读主机端口，避免每个采样周期增加一个端口引用。
    static HOST: OnceLock<libc::host_t> = OnceLock::new();
    unsafe extern "C" {
        fn mach_host_self() -> libc::host_t;
    }
    // 安全性：系统提供无参数的当前主机端口，生命周期与进程一致。
    *HOST.get_or_init(|| unsafe { mach_host_self() })
}

pub fn read_cpu() -> Option<ProcStatSample> {
    let mut count = libc::HOST_CPU_LOAD_INFO_COUNT;
    // 安全性：使用系统对应结构、容量及计数，确认系统调用成功后再读取。
    let result = unsafe {
        let mut stats = std::mem::zeroed::<libc::host_cpu_load_info>();
        if libc::host_statistics(
            host(),
            libc::HOST_CPU_LOAD_INFO,
            std::ptr::addr_of_mut!(stats).cast(),
            &mut count,
        ) != libc::KERN_SUCCESS
            || count != libc::HOST_CPU_LOAD_INFO_COUNT
        {
            return None;
        }
        stats.cpu_ticks
    };
    Some(ProcStatSample {
        idle: u64::from(result[libc::CPU_STATE_IDLE as usize]),
        total: result.into_iter().map(u64::from).sum(),
    })
}

pub fn read_memory() -> Option<(u64, u64)> {
    let mut total = 0_u64;
    let mut size = std::mem::size_of::<u64>();
    let mut count = libc::HOST_VM_INFO64_COUNT;
    // 安全性：只查询内存总量、系统页大小与页计数，输出均提供准确的缓冲区长度。
    let available = unsafe {
        let mut vm = std::mem::zeroed::<libc::vm_statistics64>();
        if libc::sysctlbyname(
            c"hw.memsize".as_ptr(),
            std::ptr::addr_of_mut!(total).cast(),
            &mut size,
            std::ptr::null_mut(),
            0,
        ) != 0
            || size != 8
            || total == 0
            || libc::host_statistics64(
                host(),
                libc::HOST_VM_INFO64,
                std::ptr::addr_of_mut!(vm).cast(),
                &mut count,
            ) != libc::KERN_SUCCESS
            || count != libc::HOST_VM_INFO64_COUNT
        {
            return None;
        }
        let bytes = libc::sysconf(libc::_SC_PAGESIZE);
        if bytes <= 0 {
            return None;
        }
        (u64::from(vm.free_count) + u64::from(vm.inactive_count)).saturating_mul(bytes as u64)
    };
    Some((total.saturating_sub(available), total))
}
