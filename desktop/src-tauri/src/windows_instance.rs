//! Per-user Windows single-instance guard.

#[cfg(windows)]
use std::os::windows::io::{FromRawHandle, OwnedHandle};

pub struct InstanceGuard {
    #[cfg(windows)]
    _handle: OwnedHandle,
}

impl InstanceGuard {
    pub fn acquire() -> Result<Option<Self>, String> {
        #[cfg(windows)]
        {
            return Self::acquire_named("Local\\com.reactor.desktop");
        }

        #[cfg(not(windows))]
        Ok(Some(Self {}))
    }

    #[cfg(windows)]
    fn acquire_named(name: &str) -> Result<Option<Self>, String> {
        {
            use windows_sys::Win32::Foundation::{
                CloseHandle, GetLastError, SetLastError, ERROR_ALREADY_EXISTS,
            };
            use windows_sys::Win32::System::Threading::CreateMutexW;

            let name: Vec<u16> = format!("{name}\0").encode_utf16().collect();
            unsafe { SetLastError(0) };
            let handle = unsafe { CreateMutexW(std::ptr::null(), 0, name.as_ptr()) };
            if handle.is_null() {
                return Err(format!(
                    "create single-instance guard: {}",
                    std::io::Error::last_os_error()
                ));
            }
            if unsafe { GetLastError() } == ERROR_ALREADY_EXISTS {
                unsafe { CloseHandle(handle) };
                return Ok(None);
            }
            return Ok(Some(Self {
                _handle: unsafe { OwnedHandle::from_raw_handle(handle as _) },
            }));
        }
    }
}

#[cfg(all(test, windows))]
mod tests {
    use super::InstanceGuard;

    #[test]
    fn a_second_owner_is_rejected() {
        let name = format!("Local\\com.reactor.desktop.test.{}", std::process::id());
        let first = InstanceGuard::acquire_named(&name).expect("first mutex");
        assert!(first.is_some());
        let second = InstanceGuard::acquire_named(&name).expect("second mutex");
        assert!(second.is_none());
        drop(first);
    }
}
