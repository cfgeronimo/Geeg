//! A Windows job object around a command: ending the job ends every process the command
//! started, also one that is no longer in its process tree or that holds its output open.
//!
//! Like the secrets crate's `dpapi.rs`, this module needs `unsafe` for the Windows calls. Each
//! block says why it is sound. Outside Windows there is no job, and the shell falls back to
//! ending the command's process.
#![allow(unsafe_code)]

use std::process::Child;

/// A job that holds a command's process and every process it starts.
pub struct Job {
    #[cfg(windows)]
    handle: windows::Win32::Foundation::HANDLE,
}

#[cfg(windows)]
impl Job {
    /// Puts the process in a new job, which ends all its processes when it is closed. `None`
    /// when Windows would not make the job or put the process in it.
    pub fn around(child: &Child) -> Option<Job> {
        use std::os::windows::io::AsRawHandle;

        use windows::Win32::Foundation::HANDLE;
        use windows::Win32::System::JobObjects::{
            AssignProcessToJobObject, CreateJobObjectW, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
            JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JobObjectExtendedLimitInformation,
            SetInformationJobObject,
        };
        use windows::core::PCWSTR;

        // SAFETY: no security attributes and no name; Windows gives a new handle or an error.
        let handle = unsafe { CreateJobObjectW(None, PCWSTR::null()) }.ok()?;
        // From here on the handle is closed when `job` is dropped, also when a step below fails.
        let job = Job { handle };
        let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        let length = u32::try_from(size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>()).ok()?;
        // SAFETY: `limits` is a valid JOBOBJECT_EXTENDED_LIMIT_INFORMATION of `length` bytes,
        // alive until the call returns; Windows only reads it.
        unsafe {
            SetInformationJobObject(
                job.handle,
                JobObjectExtendedLimitInformation,
                std::ptr::from_ref(&limits).cast(),
                length,
            )
        }
        .ok()?;
        // SAFETY: the process handle is the child's own and stays open while `child` lives,
        // which is longer than this call. Windows does not take it over.
        unsafe { AssignProcessToJobObject(job.handle, HANDLE(child.as_raw_handle())) }.ok()?;
        Some(job)
    }

    /// Ends every process in the job.
    pub fn end_all(&self) {
        use windows::Win32::System::JobObjects::TerminateJobObject;

        // SAFETY: the handle is this job's, open until the job is dropped.
        let _ = unsafe { TerminateJobObject(self.handle, 1) };
    }
}

#[cfg(windows)]
impl Drop for Job {
    fn drop(&mut self) {
        use windows::Win32::Foundation::CloseHandle;

        // SAFETY: the handle came from CreateJobObjectW and is closed once, here. Closing the
        // last handle also ends every process still in the job.
        let _ = unsafe { CloseHandle(self.handle) };
    }
}

#[cfg(not(windows))]
impl Job {
    /// There are no job objects outside Windows.
    pub fn around(_child: &Child) -> Option<Job> {
        None
    }

    pub fn end_all(&self) {}
}
