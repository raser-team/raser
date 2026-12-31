# Jobs, Logs, Locks, Resuming, and Cluster Submission

`src/raser/lifecycle/jobs.py`, `src/raser/lifecycle/scheduler.py`, and the job-scheduling portion of `src/raser/lifecycle/workflow.py` receive experiment commands dispatched by [Command-Line Interface (`raser`)](../cli.md) and stage commands from [Simulation Chain and Stage Entry Points (`stages`)](../stages/README.md). After [Experiments, Scan Points, and Seeds](experiments.md) expands scan points and [Slices and Reruns](slices.md) determines which nodes must be newly computed, these three modules take over execution: they first solve any missing device fields, then split and launch indexed jobs as local processes or via the `hep_sub`/HTCondor/Slurm cluster scheduler, write job logs and submission records, and resume after interruptions, failures, or completion of prerequisite jobs. Each individual job runs stages in dependency order; finished nodes are read by downstream stages, inspected by `raser status`, and reused by subsequent runs.

## Behavior

### Local Execution and Job Splitting

When `-b` is not passed, the main command executes pending jobs locally in one of three ways depending on the number of scan points and whether `-s` (`--jobs`) is given:

- **Single scan point with `-s` omitted**: Runs job `0` directly in the current process. If the job fails, the original exception propagates directly.
- **Multiple scan points with `-s` omitted**: Launches a separate subprocess for each scan point in turn to run job `0`. If one scan point fails, the main command prints its traceback, continues running the remaining scan points, and exits with a summary error after all finish:

  ```text
  1 of 2 points failed:
    <scan_point>: RuntimeError('the job failed: <exception_line> (<job_log>)')
  ```

  This means the subprocess for that job exited with a non-zero exit code. Open the job log in parentheses for the full traceback, fix the issue, and rerun the original command verbatim (with the same `--seed`); already completed nodes are reused by fingerprint.

- **`-s <count>` passed**: Whether there is one scan point or many, each scan point runs its pending jobs (job indices `0` through `<count> - 1`) in parallel using a local process pool (`ProcessPoolExecutor`; a single pending job runs directly without creating a pool). The maximum concurrency is $\min(\text{pending jobs},\, \text{available CPUs})$, where available CPUs come from `raser.supports.process.available_cpus(fallback=4)`: the minimum of the process CPU affinity count (falling back to `os.cpu_count()`, or `4` if unavailable) and any positive batch CPU allocation cap (`PYTHON_CPU_COUNT`, `SLURM_CPUS_PER_TASK`, `PBS_NP`, `NSLOTS`, and numeric literals for `CpusProvisioned`/`RequestCpus` in the regular file named by `_CONDOR_JOB_AD` up to 64 KiB—larger files are ignored and ClassAd expressions are not evaluated); thread-count variables such as `OMP_NUM_THREADS` do not cap process concurrency. The pool passes its concurrency to each child in `RASER_LOCAL_WORKERS`, leaving the parent environment unchanged. Nested pools multiply their concurrency limits. Each child uses its share of the available CPUs to set the default assembly thread count for field solving and to limit [readout](../core/readout.md) to at most four concurrent events per job. If a job in the pool exits with a non-zero exit code, the remaining jobs run to completion, and the main command exits with an error summarizing the failed jobs' exception lines and log paths:

  ```text
  RuntimeError: Local jobs failed for indices [1]
    job 1: <exception_line> (<job_log>)
  ```

  This means the subprocess for that job in the pool returned a non-zero exit code. Open the job log in parentheses to diagnose, fix the issue, and rerun the original command verbatim so only unfinished nodes are computed.

Before launching jobs for scan points, if the device's field does not exist yet, the main command solves it locally first; fields with identical inputs are solved only once. If a field that was just solved locally is still judged unavailable, the main command aborts immediately:

```text
RuntimeError: <stage> was made in this process and is still not ready for a point of <experiment_folder>: waiting would not help
```

This means the newly solved field is missing results needed by the current scan point or failed validation. Inspect that field node's `node.json` and job log before rerunning.

Passing `--dry-run` prints only the scan points, stages, and job statuses to be run and returns immediately. For `raser field <experiment_folder>`, it prints whether each scan point's device field is `ready`, `to be made`, or why it cannot be made.

As an example running jobs `0` and `1` in parallel at each scan point (with `--seed 1` fixed):

```bash
raser signal HPK-Si-PiN -s 2 --seed 1
```

Independent local subprocesses and pooled jobs both use [`worker_env`](../supports/README.md). Each child tries to increase its nice value by 10 so normal-priority tasks get preference. When several jobs run concurrently, each child uses one thread for BLAS and OpenMP. The main command keeps its environment and priority.

### Job Logs and Failure Summaries

Every locally executed job writes a job log.

- Independent subprocess mode and process-pool mode (multiple scan points or `-s` passed) merge the subprocess's stdout and stderr and write them to both the terminal and the job log.
- Current-process mode (single scan point with `-s` omitted) writes Python's stdout, stderr, and exception tracebacks to both the terminal and the job log; output printed directly from the C++ layer by Geant4 and ROOT appears only on the terminal.
- After a job finishes all stages requested in the current run, it prints the normal completion line `raser: the job ran its slices: <comma-separated stage names>` at the end of the log.
- When a local job fails, the main command scans backward from the end of the job log for the last Python exception line (an exception name ending in `Error`, `Exception`, `Exit`, or `Interrupt`), skipping C++ trailing lines flushed by Geant4 and ROOT on process exit, and includes it in the terminal error summary; if no line matches, it takes the last non-empty line.

### Node Locks

Each node is locked individually. A node being written carries a `.part` suffix and is renamed to its final name only when writing finishes, so every node with a final name is a complete result.

Field nodes and run directories use a non-blocking exclusive file lock (`fcntl.flock`). The Gmsh mesh cache uses a blocking lock as described below. If the non-blocking lock is already held by another process, the command prints only the line below and exits immediately:

```text
<target> is run by another process now; run the command again when it is done
```

This means another `raser` process is currently writing the same result. Wait for it to finish and rerun; you can check progress with `raser status`.

When the underlying filesystem does not support `flock` (the system call returns `ENOLCK`, `ENOTSUP`, `EOPNOTSUPP`, or `EINVAL`), the program prints a single warning line and continues running:

```text
warning: <lock_file> cannot be locked here (No locks available): nothing keeps another command off it
```

This means the network filesystem hosting the experiment directory does not support file locks, leaving concurrent writes unprotected. In that case, avoid issuing concurrent write commands to the same experiment manually; use `raser status` or `--dry-run` to check progress. `raser status` deletes a dead submission record only when it acquires the run-folder lock and confirms on reread that the record still names the same job (leaving the record intact when the lock is busy, unsupported, or replaced, while an unready shared slice still reports `waiting`). For runs with view generations, even when the run-folder lock could not be held, the command still checks under the views lock whether its generation remains active before clearing marks or directories, filtering submission records, writing `run.json`, and launching or submitting jobs; if a newer command has taken over, it prints the takeover notice and stops immediately, and while unlocked it never deletes submission records of other or current generations (nor auto-deletes and resubmits on a negative liveness query), preventing concurrent lockless runs from deleting a newer or concurrent live record, reverting `run.json`, or resubmitting stale jobs.

The lock of the Gmsh mesh cache directory is given in [`stages/field`](../stages/field.md#gmsh-mesh-preparation-fingerprinting-and-publishing-ensure_gmsh_mesh).

### Cluster Submission and Host Submission Queue

When `-b` (`--batch`) is passed, the main command submits pending jobs via the cluster scheduler selected by `RASER_SCHEDULER`; if `-s` is omitted, job `0` is submitted. When a scan point has only `1` pending job, the main command writes a single-job executable script `<command_name>.job` (mode `0o755`) and submits it once; when a scan point has `2` or more pending jobs, the main command writes **1 shared parameterized script** `<batch_name>.job` (mode `0o755`) and submits the whole batch in a single scheduler call under one job-cluster ID (`hep_sub`/HTCondor tracks `ClusterId.ProcId`, while Slurm job arrays track `JobId_TaskId`). When written before the subcommand as a global option, `-b` can be stacked as `-b`, `-bb`, `-bbb`, etc., setting the memory tier to $\max(\text{-mem},\, \text{count of global } \texttt{b})$ and requesting $8000 \times \text{tier}\ \text{MB}$ of memory unless overridden by `RASER_CLUSTER_MEMORY_MB` (a positive integer in $\text{MB}$). Per-job CPU cores are configured by `RASER_CLUSTER_CPUS` (default `1`), and an optional walltime limit can be set with `RASER_CLUSTER_WALLTIME` and mapped automatically to the active backend. Top-level `-t` (`--test`) takes effect when given together with `-b`, whether the `-b` is a global option before the subcommand or a subcommand option after it, checking and previewing submission information (for multiple jobs, previewing the 1 shared batch script, optional `.sub`, and 1 batch submit command) without writing scripts or submitting; giving it without `-b` exits with an error.

Job scripts and submission files are stored in `<experiment>/jobs/`; see [Common Infrastructure (`supports`)](../supports/README.md) for path resolution. At startup, each script clears login-node X11 variables and container X11 binds, exports `RASER_CLUSTER_JOB=1` and absolute planning-time path variables (see Rules and Interface below); from a source tree it first `cd`s to the repository root to source `env/setup_cvmfs.sh <route>` (or `env/setup.sh` when `RASER_ENV_ROUTE` is unset) and then returns to the submission working directory before running the command, whereas for an installed Python package it `cd`s straight to the submission working directory and inherits the scheduler environment.

As an example submitting two jobs requesting two memory tiers (`16000 MB`):

```bash
raser -bb signal HPK-Si-PiN -s 2 --seed 1
```

Under the default scheduler `hep_sub`, a single job executes `hep_sub -o <jobs_dir> -e <jobs_dir> <job_file> -mem 16000 -g <current_dir_group>` (appending `-cpu <cpus>` when `RASER_CLUSTER_CPUS > 1` and the mapped `-wt <tier>` when `RASER_CLUSTER_WALLTIME` is set); two or more pending jobs append `-n 2 -argu "%{ProcId}"` after those resource flags to submit in one call, and the shared script translates the passed `ProcId` into the real `--job-index`. Under `RASER_SCHEDULER=condor`, an additional `<command_name>.sub` (or `<batch_name>.sub` for multiple jobs) is generated and `condor_submit <sub_file>` is executed, with multi-job `.sub` contents like:

```text
executable = /.../HPK-Si-PiN/signal/jobs/<batch_name>.job
arguments = $(job_index)
output = /.../HPK-Si-PiN/signal/jobs/<batch_name>.job_$(job_index).$(ClusterId).out
error = /.../HPK-Si-PiN/signal/jobs/<batch_name>.job_$(job_index).$(ClusterId).err
log = /.../HPK-Si-PiN/signal/jobs/<batch_name>.$(ClusterId).log
request_cpus = 1
request_memory = 16000
getenv = True
+JobFlavour = "workday"
queue job_index from (
0
1
)
```

A single-job `.sub` omits `arguments`, writes `<command_name>.out`/`.err`/`.log`, and ends with `queue`. Non-CERN HTCondor sites (such as DESY NAF, Fermilab, or university pools) can explicitly set `RASER_CONDOR_JOB_FLAVOUR=""` to omit `+JobFlavour` and pass site-specific ClassAd lines via `RASER_CONDOR_EXTRA` (such as `+RequestRuntime = 3600`).

Under the `slurm` backend, no `.sub` file is generated; `sbatch --parsable` is invoked directly to submit `<command_name>.job` (single job) or the shared `<batch_name>.job` with `--array=<compacted_indices>` (multiple jobs):

```text
sbatch --parsable --job-name=<batch_name> \
  --output=/.../HPK-Si-PiN/signal/jobs/<batch_name>.job_%a.%A.out \
  --error=/.../HPK-Si-PiN/signal/jobs/<batch_name>.job_%a.%A.err \
  --cpus-per-task=1 --mem=16000M [--time=...] \
  [--partition=...] [--account=...] [--qos=...] \
  --array=0-1 [RASER_SLURM_EXTRA...] /.../HPK-Si-PiN/signal/jobs/<batch_name>.job
```

The shared batch script reads the actual `--job-index` directly from `$SLURM_ARRAY_TASK_ID`; Slurm automatically exports `SLURM_CPUS_PER_TASK` on worker nodes, coordinating with `raser.supports.process.available_cpus()` to bound in-job concurrency.

When configuration validation or cluster submission fails, the program reports errors at the corresponding trigger point (`ValueError` raised during configuration validation propagates directly without being wrapped in `RuntimeError`):

- **`-mem` is `0` or negative**: Raises `ValueError: Indexed job memory level must be positive` (or `ValueError: Batch memory level must be positive` when calling `scheduler.plan_job` or `scheduler.plan_batch` directly). Change `-mem` to a positive integer.
- **`RASER_SCHEDULER` is invalid or `"auto"` fails detection**: Raises `ValueError: Unknown scheduler: <value>` for values outside `"hep_sub"`, `"condor"`, `"slurm"`, `"auto"`; when `"auto"` finds none of `hep_sub`, `condor_submit`, or `sbatch` in `PATH`, raises `ValueError: Cannot auto-detect a cluster scheduler: none of hep_sub, condor_submit, sbatch found in PATH; set RASER_SCHEDULER explicitly`.
- **`RASER_CLUSTER_CPUS` is not a positive integer**: Raises `ValueError: Invalid RASER_CLUSTER_CPUS: <value!r>; expected a positive integer`.
- **`RASER_CLUSTER_MEMORY_MB` is not a positive integer**: Raises `ValueError: Invalid RASER_CLUSTER_MEMORY_MB: <value!r>; expected a positive integer (MB)`.
- **`RASER_CLUSTER_WALLTIME` has an invalid format or exceeds the mapped ceiling**: Raises `ValueError: Invalid RASER_CLUSTER_WALLTIME: <value!r>; expected duration like 30m, 2h, 1d, or HH:MM:SS` on invalid format or total seconds $\le 0$; raises `ValueError: RASER_CLUSTER_WALLTIME exceeds hep_sub maximum (2592000 s / 30 d): <value!r>` above `hep_sub`'s maximum tier; in `condor` mode without an explicit `RASER_CONDOR_JOB_FLAVOUR`, raises `ValueError: RASER_CLUSTER_WALLTIME exceeds HTCondor JobFlavour maximum (604800 s / 7 d): <value!r>` above the maximum `JobFlavour` (when `RASER_CONDOR_JOB_FLAVOUR` is set explicitly, including `""`, `RASER_CLUSTER_WALLTIME` format is still validated, while the `JobFlavour` ceiling check is skipped); `slurm` formats the exact duration directly as `--time=HH:MM:SS` or `--time=D-HH:MM:SS` without tier clamping.
- **`RASER_CONDOR_JOB_FLAVOUR` is non-empty and not allowed**: Raises `ValueError: Unknown HTCondor job flavour: <value>` (see Interface table for allowed values, or set `""` explicitly to omit `+JobFlavour`).
- **`RASER_CONDOR_EXTRA` contains a `queue` directive**: Raises `ValueError: RASER_CONDOR_EXTRA must not contain a queue directive`.
- **`RASER_SLURM_PARTITION` / `RASER_SLURM_ACCOUNT` / `RASER_SLURM_QOS` contains whitespace**: Raises `ValueError: Invalid <var_name>: <value!r>; must not contain whitespace`.
- **`RASER_SLURM_EXTRA` has unmatched quotes or contains `--array` / `-a` / `--clusters` / `-M`**: Raises `ValueError: Invalid RASER_SLURM_EXTRA: <reason>` on quoting errors; raises `ValueError: RASER_SLURM_EXTRA must not contain --array/-a` if any token matches `^(--array(=|$)|-a)` case-sensitively, or `ValueError: RASER_SLURM_EXTRA must not contain --clusters/-M` if any token matches `^(--clusters?(=|$)|-M)`.
- **Cluster submission fails**: When writing files or calling `hep_sub`/`condor_submit`/`sbatch` fails with a non-zero exit (or writing to the queue file fails), raises:

  ```text
  RuntimeError: Cluster accepted indices []; failed indices [0, 1]
  ```

  When `RASER_SUBMIT_QUEUE` is enabled, `accepted` in the message becomes `queued`:

  ```text
  RuntimeError: Cluster queued indices []; failed indices [0, 1]
  ```

  Inspect the chained original exception (such as temporary scheduler rejection, job quota exceeded, group permissions, or an unwritable queue path), resolve it, and rerun the command. If scheduler output cannot be decoded as UTF-8, raises `RuntimeError: Cluster submission status unknown for indices <all> (scheduler output could not be decoded); check the cluster queue before retrying` so you can inspect the queue before retrying. If the scheduler already accepted the batch but an `Exception` (such as disk full) occurs while recording an individual submission callback, the loop still attempts to record all remaining accepted indices and then raises `RuntimeError: Cluster <accepted|queued> indices <all>, recorded indices <recorded>, but failed to record indices [<failed (job_id)>]` (chained from the first exception) rather than falsely reporting the whole batch as rejected; verify the reported cluster job IDs in the queue before retrying to avoid duplicating the failed index. In direct submission mode, **same-generation resumes** (with `--seed-folder` and `--generation`) and untagged runs reusing their `run_id` (such as `raser field`) skip jobs that already have valid submission records; rerunning a sliced command without `--generation` starts a new generation, reuses completed nodes, and resubmits unfinished jobs (see below).

When running inside a SIF container without scheduler client tools, the host wrapper sets `RASER_SUBMIT_QUEUE` to a temporary queue file. While this variable is non-empty, the program appends each scan point's submission command (collapsed to 1 batch submission command for multiple jobs) to the queue file; the host submits the queued lines only when the container command exits with status `0` (if it exits non-zero, e.g. while waiting on an unready prerequisite, the host does not auto-submit the queue). Because cluster job IDs are unavailable when writing to the queue, the main run skips recording its own `"command"` (while a shared field record still retains external `waiting` entries as before) and prints before submitting:

```text
the jobs go to the queue the host submits: a job that waits for others is not started again by itself; run the command again when those are done
```

Skipping the original command record prevents the whole batch from being resubmitted repeatedly once jobs finish. After confirming via cluster tools or `raser status` that prerequisite device fields or upstream nodes have all completed, rerun the original command on the host. Because this mode skips writing submission records, rerunning the same `-b` command before queued jobs finish will enqueue duplicates.

### Submission Records and Automatic Cluster Resume

After submitting directly to the scheduler and extracting the job ID, the main command atomically writes one submission record `batch/<first_slice>_<job>.<generation>.submitted` per job submission (keyed by its first slice so disjoint partial submissions keep separate records without multiplying files across multi-channel slices), named with the generation of this run; single-job submissions record `"job"` as `"<ClusterId>"` (or `"<JobId>"` for Slurm), whereas batch submissions record exact per-task IDs—`"<ClusterId>.<ProcId>"` (e.g., `"123456.0"`, `"123456.1"`) for `hep_sub`/HTCondor and `"<JobId>_<job_index>"` (e.g., `"4800102_1"`, `"4800102_4"`) for Slurm—so an individual failed task can be detected and resubmitted cleanly; each record also holds the submission timestamp, that generation, and `"slices"` listing the covered slices (legacy per-slice records without `"slices"` and legacy job IDs without a subtask suffix remain readable). A run without view generations (such as `raser field` or a field solved for another experiment) receives a unique `run_id` and writes `batch/<first_slice>_<job>.<run_id>.submitted`, with `"generation": null` and `"run_id"` recorded:

```json
{"job": "123456.0", "time": "2026-11-22 04:30:00", "generation": ".seed_1.20261122_043000_3fa2c1", "slices": ["deposit", "current", "readout"]}
```

Each distinct submission writes its own `run.<generation>.json` or `run.<run_id>.json` (with leading `.` stripped from `<generation>`) and atomically swaps the `run.json` symlink to point to it; each dispatched job reads the record of its own submission via `--generation` or `--run-id`, ensuring **the inputs a job reads are never overwritten by another submission** (even under `RASER_SUBMIT_QUEUE` host queueing without `.submitted`, `analysis`-only changes, or concurrent check-and-write races). Within the same run, mutable control fields may be updated in place: an untagged run that is not out of date and has unchanged job inputs reuses its existing `run_id` and updates `run.<run_id>.json` (such as job counts or `waiting`); a cluster resume reuses the same generation to update `run.<generation>.json`; and `_start_again` updates `waiting` in place on the current record under lock. Once the job finishes the corresponding stage, it deletes only the submission records under its own generation or `run_id`. A newer command of the same seed label or `run_id` writes records named with the newer tag, out of reach of the jobs of the older one; the records of the older one are cleared by the command that switches the tag and submits directly to the cluster, not by local execution or `RASER_SUBMIT_QUEUE` queueing.

Cluster job scripts export `RASER_CLUSTER_JOB=1`. When a cluster job newly finishes at least one requested stage during its run, it automatically relaunches commands waiting on it in order before exiting:

1. **External waiting commands**: For example, when an experiment in `-b` mode triggers a missing device field solve (see [Field Solving Stage (`stages/field`)](../stages/field.md)), that experiment's command and working directory are recorded as waiting on the field job. The project the command runs in (`RASER_PROJECT_PATH`), its calling folder (`RASER_CALL_PATH`), its component search path (`RASER_COMPONENT_PATH`), and a snapshot of its scheduler and cache environment (`scheduler_env`: `RASER_SCHEDULER`, `RASER_CLUSTER_CPUS`, `RASER_CLUSTER_MEMORY_MB`, `RASER_CLUSTER_WALLTIME`, `RASER_CONDOR_JOB_FLAVOUR`, `RASER_CONDOR_EXTRA`, `RASER_SLURM_PARTITION`, `RASER_SLURM_ACCOUNT`, `RASER_SLURM_QOS`, `RASER_SLURM_EXTRA`, `RASER_EMISSION_CACHE`) are recorded as well. When the field job finishes, it restarts that command in its original working directory, project, calling folder, and scheduler settings, not in the field job's own project, calling folder, component path, or resource configuration; keys unset when recorded are also removed from the subprocess environment on restart (while an explicitly empty `RASER_CONDOR_JOB_FLAVOUR=""` stays empty). It is removed from the waiting list once it exits with code `0`. The recursion depth limit is `8` levels. The waiting list is kept in the field run record pointed to by `run.json`; a command adding itself to it and a field job taking a command off it both first take a lock beside the field folder (waiting for it when another holds it), and resolve through `run.json` to read the list again under the lock before writing it back, so neither writes over the other; a rerun of the field that no command waits for keeps the list already there. `run.<generation>.json`/`run.<run_id>.json`, the `run.json` symlink, and `config.json` are first written to a temporary file in the same folder and then replace the old file or symlink whole, so a command or job reading it meanwhile sees the old record or the new one, never one half written, and newer writes never overwrite an older run's separate record file.
2. **This experiment's own command**: During direct `-b` submission, the main command records the original command and working directory only for folders that other scan points of the run wait on (independent batch points with no dependent points omit it, avoiding extra CLI restarts on every finished cluster job). This is used to automatically submit downstream scan points once shared upstream nodes finish. The command restarts in the recorded working directory and in the job's own project; when the restart succeeds, only that caller collects and publishes. The recursion depth limit equals the number of stages in the chain.

Before each automatic relaunch, the job prints `starting the command again: raser <command>` and increments `RASER_RESUBMIT_DEPTH` by `1` in the subprocess environment. To handle another job finishing concurrently and still holding a lock, each relaunch tries up to `4` times, waiting `30 s` between consecutive attempts. Because the relaunch runs on a cluster node where `RASER_CLUSTER_JOB=1` remains set, jobs that already have submission records are skipped directly and only previously unsubmitted jobs are submitted.

When automatic resume fails or reaches the nesting depth limit, one of the following three lines appears at the end of the job's `.out` log:

```text
the command did not start again in 4 tries: give it again when the jobs it waits for are done
not starting the command again: <depth> starts deep, as many as the slices of the chain
not starting raser ...: 8 starts deep
```

The first line indicates that all `4` attempts (each `30 s` apart) returned non-zero, commonly because another job held the lock or the worker node lacked the runtime environment or scheduler client. The last two lines indicate that automatic relaunch reached its nesting depth limit (the number of stages in the chain for this experiment's command, or `8` levels for external waiting commands), so the program stopped intentionally to prevent cyclic submission. Check the output below each `starting the command again: raser ...` in `.out`/`.err` under `<experiment>/jobs/`; once prerequisite jobs complete, rerun the original command manually on a login node to continue.

### Resuming After Interruption

After an interruption or failure, rerun the same command verbatim (with the same `--seed`) to resume: completed nodes are reused by fingerprint, half-written nodes carry `.part`, and only nodes with final names count as results. When the code version differs from the one recorded in a node, only a notice is printed and the result is reused as usual.

On rerun, jobs already submitted to the cluster that have not yet finished are handled according to the scheduler's response. When rerunning `-b` on a login node (per `_run_points` pass, such as same-generation or shared-`run_id` resumes) or running `raser status` (per `status.run`), the program first reads the current folder's candidate submission records and then queries the scheduler once on the first record requiring verification (`hep_sub` runs `hep_q -u <current_user>`, `condor` runs `condor_q -af ClusterId ProcId`, and `slurm` runs `squeue -u <current_user> -h -r -o %i`, with a `120 s` timeout), reusing that snapshot in steady state when all checked records are live (making zero calls when no records need checking, refreshing once if a later folder has a record missing from an earlier snapshot or on concurrent generation switches / replacement submissions so newly submitted live jobs are never deleted; separate `execute` calls such as distinct shared fields keep separate passes):

| Job situation | Local rerun | Login-node `-b` rerun | Cluster-node automatic resume |
| --- | --- | --- | --- |
| All requested stages are done | Skip | Skip | Skip |
| Not done, no submission record | Compute missing nodes | Submit | Submit |
| Not done, submission record exists but is not of the generation of this run (an older generation, or the older format without one) | Run directly | Delete submission record and resubmit | Delete submission record and resubmit |
| Not done, submission record exists, scheduler confirms still on cluster | Run directly | Skip, print `are submitted already` | Skip |
| Not done, submission record exists, scheduler confirms no longer on cluster | Run directly | Delete submission record and resubmit | Skip |
| Not done, submission record exists, scheduler error or `120 s` timeout | Run directly | Leave as is | Skip |
| Required device field or upstream node not done yet | Skip and print wait reason | Skip and print wait reason | Skip and print wait reason |

Terminal notices for each situation are shown below. `<location>` at the start of each line is the scan point of the job.

- **Still on the cluster**:

  ```text
  <location>: jobs [0, 1] are submitted already
  ```

  Those jobs are already queued or running on the cluster; the command skips them to avoid duplicate submissions—simply wait for them to finish.

- **Record not of this run**:

  ```text
  <location>: <record_name> was submitted for another run: its job is submitted again
  ```

  Running the same command again makes a new generation, and a job of the older generation that starts from the queue finds it is no job of this one and exits doing nothing; so the command that switches the generation and submits directly to the cluster, when it holds the run-folder lock, first deletes the records in `batch/` that are not of this generation (those of older generations, and the older format without one in the name), then submits the job again for this generation, without asking the scheduler; when the run-folder lock could not be held (`flock` fallback), cross-generation deletion is skipped and the command rechecks active-generation status around filtering and before writing `run.json`, stopping immediately if taken over; local execution and `RASER_SUBMIT_QUEUE` queueing do not go through this step.

- **Gone from the cluster**:

  ```text
  <location>: job 0 (123456.0) is no more on the cluster: it failed and is submitted again
  ```

  The scheduler confirmed that the job (single-job records show `123456`, batch records show `123456.0` or Slurm `4800102_0`) is no longer on the cluster while it remains unfinished. The program deleted the stale submission record and resubmitted it; the resubmitted job still reuses completed upstream nodes. Check the previous job's `.out`/`.err` under `<experiment>/jobs/` to diagnose the failure (for example, raise `-mem` or `RASER_CLUSTER_MEMORY_MB` if it was killed for exceeding memory).

- **Scheduler cannot be queried**:

  ```text
  <location>: job 0 (123456): the scheduler cannot be asked; left as it is
  ```

  Scheduler configuration or auto-detection failed, or calling `hep_q`, `condor_q`, or `squeue` failed, could not find the command, or timed out after `120 s`; the program keeps the submission record and leaves the job unchanged. Switch to a login node with the scheduler client, check `RASER_SCHEDULER`, and rerun once the scheduler recovers; if you have confirmed manually that the job ended, remove its submission record and rerun.

- **Record gone while it was read**:

  ```text
  <location>: job 0: its record went while it was read; not submitted this time
  ```

  The record was deleted between listing and reading it: the job just finished, or `raser status` found it gone from the cluster. It is not submitted this time and the other jobs are handled; the next resume handles it as things are then.

- **Waiting on a device field or upstream node**:

  ```text
  <location>: jobs <job_index_list> wait for <dependency_description>; run the command again when it is done
  ```

  A required device field has not finished solving yet, or an upstream node being computed by another scan point has not finished writing yet. The command skips those jobs. With `-b` direct submission, whenever every unready device field waited on has this command recorded in its waiting list and every unready upstream scan point waited on was scheduled in this same run (both conditions must hold when both kinds of dependency are present), it prints `<location>: jobs <job_index_list> wait for <dependency_description>; they start again by themselves when it is done` and is **not** added to the failed list; one whose field another command is solving is not recorded in that field job's waiting list, is added to the failed list, and nothing restarts this command when the field is done. In every other case (local runs, the host submission queue, or a lock held by another local process) the point is added to the failed list: wait for the prerequisite job to finish and rerun the original command. The recursion depth limit is checked later in `_start_again` once the upstream job finishes (when reached, the finished job stops relaunching and prints a notice as described above; the submitting command itself does not mark the waiting point as failed).

## Rules

### Built-in Constants

The table below lists the built-in constants in `jobs.py`, `scheduler.py`, and the job-scheduling portion of `workflow.py`. They are hardcoded in the source:

| Constant | Value | Unit | Definition location and meaning |
| --- | --- | --- | --- |
| Default process-pool fallback concurrency | `4` | processes | `available_cpus(fallback=4)` in `run_indexed_jobs` of `jobs.py`; fallback CPU count when process affinity and `os.cpu_count()` are unavailable |
| `_RAISED` | `^[A-Za-z_][\w.]*(Error\|Exception\|Exit\|Interrupt)\b` | None | `jobs.py`; regex scanned backward from the end of a log to match a Python exception line |
| Memory per tier | `8000` | $\text{MB/tier}$ | Default `memory_mb = 8000 * batch_level` in `cluster_resources` of `scheduler.py` (when `RASER_CLUSTER_MEMORY_MB` is unset); megabytes per memory tier |
| `_NAME_BYTES` | `200` | $\text{B}$ | `scheduler.py`; maximum UTF-8 byte length of cluster script basenames (`command_name` and `batch_name`); longer names truncate the prefix to `183` $\text{B}$ and append `_` plus a `16`-character hex SHA-256 digest |
| Script file permissions | `0o755` | None | `gen_job` in `scheduler.py`; permissions set on written `.job` scripts |
| `_ALLOWED_CONDOR_FLAVOURS` | `{"espresso", "microcentury", "longlunch", "workday", "tomorrow", "testmatch", "nextweek"}` | None | `scheduler.py`; allowed `+JobFlavour` values for the `condor` backend |
| `hep_sub` walltime caps | `test: 300`, `short: 1800`, `mid: 360000`, `long: 2592000` | $\text{s}$ | `scheduler.py`; inclusive (`<=`) upper bounds in seconds used when mapping `RASER_CLUSTER_WALLTIME` upward to `hep_sub -wt` (guaranteed common limits across site groups) |
| `condor` walltime flavour caps | `espresso: 1200`, `microcentury: 3600`, `longlunch: 7200`, `workday: 28800`, `tomorrow: 86400`, `testmatch: 259200`, `nextweek: 604800` | $\text{s}$ | `scheduler.py`; inclusive (`<=`) upper bounds in seconds used when mapping `RASER_CLUSTER_WALLTIME` upward to `+JobFlavour` while `RASER_CONDOR_JOB_FLAVOUR` is unset |
| Cluster job ID regex | `submitted to cluster (\d+)` (`hep_sub`/`condor`); `^([0-9]+)(?:;[^\s;]+)?$` (`slurm`) | None | `submit_job`/`submit_batch` in `scheduler.py`; extracts the cluster `ClusterId` or `sbatch --parsable` `JobId` from scheduler stdout |
| Scheduler query timeout | `120` | $\text{s}$ | `timeout=120` in `alive_jobs` of `scheduler.py`; timeout for a single `hep_q`, `condor_q`, or `squeue` call |
| `_WORKER_UNSET` | `("DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR", "APPTAINERENV_DISPLAY", "APPTAINERENV_XAUTHORITY", "SINGULARITYENV_DISPLAY", "SINGULARITYENV_XAUTHORITY")` | None | `scheduler.py`; the `7` display environment variables cleared with `unset` at the top of job scripts |
| `_WORKER_BIND_VARIABLES` | `("APPTAINER_BIND", "APPTAINER_BINDPATH", "SINGULARITY_BIND", "SINGULARITY_BINDPATH", "BINDPATH", "RASER_SIF_BIND", "RASER_SIF_EXTRA_BINDS")` | None | `scheduler.py`; the `7` container bind environment variables filtered to drop X11 mount entries in job scripts |
| `JOB_ENDED` | `"raser: the job ran its slices"` | None | `workflow.py`; normal completion line prefix printed after a job finishes all requested stages |
| `_STARTS` | `4` | attempts | `_run_again` in `workflow.py`; maximum number of automatic relaunch attempts after a cluster job ends |
| `_PAUSE` | `30` | $\text{s}$ | `_run_again` in `workflow.py`; wait time between consecutive automatic relaunch attempts |
| `_WAITING_DEPTH` | `8` | levels | `_start_again` in `workflow.py`; maximum recursion depth for automatically relaunching external waiting commands |
| Experiment resume depth limit | Number of stages in the chain | levels | `_start_again` in `workflow.py`; maximum recursion depth for automatically relaunching this experiment's command |
| Ignored lock `errno` set | `{ENOLCK, ENOTSUP, EOPNOTSUPP, EINVAL}` | None | `_lock` in `workflow.py`; error numbers for which unsupported `flock` prints only a warning and continues |

### Locking and Device Field Preparation

1. **Dispatching single-job entry**: A single-job process dispatched by the main command prints a single dry-run notice line and returns immediately without locking, writing files, or submitting when `--dry-run` (or `-t` with `-b`) is also passed; otherwise it jumps directly into `_run_job` to execute that job. Like a command that runs its points in its own process, the job runs its stages inside the project of the experiment and `component_directory(<experiment folder>)`, so a relative path a stage reads at run time (such as `geom/pcb.gdml` in `gdml.file`) is relative to the experiment folder, not to the folder the job was started in (see [Common Infrastructure (`supports`)](../supports/README.md)).
2. **Locking (`_lock`)**: Opens the lock file and calls `fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)`:
   - on `BlockingIOError`, closes the handle and raises `Running(f"{what} is run by another process now; run the command again when it is done")`. `Running` inherits from `SystemExit` and exits after printing only this line;
   - on `OSError` with `error.errno` in `{ENOLCK, ENOTSUP, EOPNOTSUPP, EINVAL}`, prints `warning: <path> cannot be locked here (<error.strerror>): nothing keeps another command off it` and returns `None`; any other `OSError` propagates unchanged. Stage-node and run locks use non-blocking mode; see [`stages/field`](../stages/field.md#gmsh-mesh-preparation-fingerprinting-and-publishing-ensure_gmsh_mesh) for Gmsh mesh cache locking.
3. **Preview return**: When `kwargs["dry_run"]` is true, prints the plan and returns immediately; with `-t` it also prints the candidate job script, submission description, and submit command for each point with work left (a single pending job uses `scheduler.main(..., is_test=True)`; multiple pending jobs use `scheduler.main_batch(..., is_test=True)` to preview 1 shared batch script and 1 batch submit command; preview runs before `_make_shared` and before waiting or already-submitted filtering, so when a shared field is missing a real submission starts the field job first and defers downstream jobs, and passes the new generation created for that run as `--generation` whereas preview reuses any generation already in `run.json`), printing only, writing no script, and submitting none (for the read-only boundary of the mesh see [`stages/field`](../stages/field.md#gmsh-mesh-preparation-fingerprinting-and-publishing-ensure_gmsh_mesh)).
4. **Preparing device fields (`_make_shared`)**:
   - iterates over the device fields required by all scan points, processing identical inputs only once;
   - invokes the solver entry point for any missing device field (in `-b` mode, also passes this experiment's command and working directory as waiting on it); if `Running` is caught, prints `f"{name}: {running}"` and continues so downstream scan points enter the waiting state;
   - asks before and after solving why a device field cannot be made (`Shared.refused`; the only reason so far is [stopping early at the current limit](../stages/field.md)); given a reason, prints `f"{name}: {why}"` and neither solves nor waits;
   - when neither `-b` nor `--dry-run` is active, if the device field is still unavailable after solving finishes, raises `RuntimeError(f"{name} was made in this process and is still not ready for a point of {root}: waiting would not help")`.
5. **Executing scan points and summarizing**: Launches jobs for each scan point in turn. If any scan point fails, raises `SystemExit("\n".join([f"{len(failed)} of {len(todo)} points failed:", *failed]))` once all points have been processed.

When running `raser field <experiment_folder>` standalone, the entry point calls `workflow.make_shared`: it reads `config.json` read-only and expands scan points from it; when `dry_run` is true, it prints `<root>: <name> <state> for <options>` for each point, the state being `ready`, `to be made` or why the device field cannot be made, and otherwise invokes `_make_shared` directly, raising `SystemExit` with the reasons once everything is processed when a device field cannot be made (except for the two kinds of command in item 1 of the next section).

### Scan-Point Scheduling and Job Launch

For each scan point, execution proceeds in the following order (for runs with a generation, `generation_active(root, generation)` is checked under `views_lock` before clearing marks or old run folders, writing `run.json`, and launching jobs—and rechecked under `_waiting_lock` inside `_write_record`; if the generation is no longer active, the command prints `<root>: <generation> is no longer the run of <tag>: a newer command took it over; nothing to go on with` and stops immediately without analysing or publishing views):

1. **Filtering out jobs waiting on prerequisites**: If a required device field is unavailable or an upstream node being computed by another scan point has not finished writing, those jobs are removed from the pending list and a waiting notice is printed; the point is recorded in `failed` only when submission-time checks fail to confirm `-b` direct submission with every waited-on shared field tracked and every waited-on upstream scan point scheduled in this run (recursion depth is not checked here). A point whose device field cannot be made (`_make_shared` gave a reason) starts no job and the reason goes into `failed`; two kinds of command only print the reason and do not count it as a failure: one that a cluster job started again (with `--generation`), or `_run_again` would take it for not started and try again; and one with `-b` and a nonempty `RASER_SUBMIT_QUEUE`, or the host would not submit the queued jobs of the other points.
2. **Recording resume information and filtering submitted jobs**: Skipped when `-b` is set and `RASER_SUBMIT_QUEUE` is non-empty; when `-b` is set and `RASER_SUBMIT_QUEUE` is unset or empty, records the original command tokens stripped of internal resume arguments along with `os.getcwd()` only when another scan point of the same run waits on this folder in `before`, then calls `_not_submitted` to filter pending jobs:
   - when this run has a generation or `run_id` and holds the run-folder lock (`_lock(_folder_lock(folder), ...)` returned a non-`None` handle), first deletes every submission record in `batch/` whose name does not end with `.<this tag>.submitted` (those of other runs, and the older format without a tag in the name), printing `<record_name> was submitted for another run: its job is submitted again` for each; when the run-folder lock was not held, skips this step and leaves records of other runs intact;
   - eagerly reads all candidate records for the pending jobs in this folder and filters them against pending slices using `"slices"` (falling back to the filename prefix for legacy records without `"slices"`): keeps any job with no matching record;
   - when all matching candidate records listed disappear before `is_file()` or during `read_text()` (`FileNotFoundError`), prints `job <index>: its record went while it was read; not submitted this time` and does not submit it this time;
   - skips directly if environment variable `RASER_CLUSTER_JOB` is non-empty;
   - if `RASER_CLUSTER_JOB` is unset, lazily invokes `scheduler.alive_jobs()` on the first record requiring verification in `_run_points` to obtain a `LiveJobs` snapshot reused across points and jobs (if a later point has a record missing from an earlier snapshot, refreshes `alive_jobs()` once after that point's eager read so no job is ever declared dead from a snapshot predating its read); checks each recorded `"job"` via `live.contains(job)`: when unlocked (`locked=False`), never deletes or auto-resubmits on a negative result—leaves the record on disk with a notice to avoid deleting a concurrent live submission; when locked and confirmed dead, prints `is no more on the cluster: it failed and is submitted again`, deletes the dead record, and keeps the job for resubmission only if no other covering record is alive or uncertain (otherwise removes only the dead record with `is no more on the cluster; removing stale record`); if the snapshot is `None` (scheduler unreachable), prints `the scheduler cannot be asked; left as it is` and skips it; if still alive, skips it silently;
   - independently, `raser status` also eagerly reads a folder's candidate submission records before querying and reuses the `scheduler.alive_jobs()` snapshot across folders in steady state (zero calls when nothing needs checking), refreshing on demand in three cases so live jobs are never deleted: (1) a folder contains a job missing from an earlier folder's snapshot, (2) `_settled` retries after a concurrent generation/tag switch, or (3) `_on_cluster` detects a replacement job ID under the folder lock. A dead record is unlinked only when the folder lock is acquired and reread confirms the same job ID (otherwise it is kept on disk while still reporting `failed`, or `waiting` when a shared slice is unready);
   - after the loop, if any jobs were skipped as submitted, prints `<location>: jobs <sorted_skipped_job_indices> are submitted already`;
   - rechecks `generation_active` once `_not_submitted` returns and stops immediately without overwriting `run.json` or submitting if taken over; writes `run.json`, and moves on to the next scan point if no jobs remain after filtering.
3. **Three-way job launch (`_start`)**: Let `single = kwargs.get("jobs") is None and not kwargs["batch"]` and `alone = len(todo) == 1`; `_start` prefers the caller-supplied `_generation` / `_run_id` (falling back to reading `run.json` when absent):
   - **Current-process mode (`single and alone`)**: Calls `_run_job` directly inside `with _logged(<job_log>):`. `_logged` uses `_Both` to mirror `sys.stdout` and `sys.stderr` to both the terminal and the log file; on `BaseException`, writes `traceback.format_exc()` to the log before re-raising unchanged, and restores standard streams in `finally`.
   - **Independent subprocess mode (`single and not alone`)**: Builds the job's subcommand tokens and calls `_own_process`, which invokes `jobs._run_local_job(words, <job_log>)`. `_run_local_job` runs the current Python interpreter with `subprocess.Popen(..., stdout=PIPE, stderr=STDOUT, text=True, bufsize=1)` to line-buffer and forward output to both the terminal and the log. On a non-zero exit code, calls `jobs.last_line(log)` (collects non-empty lines, returning `"no log"` if the file is missing or `"an empty log"` if empty, scans backward for the first line matching `_RAISED`, or falls back to the last line) and raises `RuntimeError(f"the job failed: {jobs.last_line(log)} ({log})")`.
   - **Local process-pool or cluster mode (`not single`)**: When `-b` is set and `RASER_SUBMIT_QUEUE` is non-empty, first prints the host-queue notice line. Then calls `jobs.run_indexed_jobs(..., count=len(left), use_cluster=kwargs["batch"], mem=kwargs["mem"], destination=<"." for an application experiment, else the first command word>, indices=left, ...)`:
     - when `use_cluster=False`, runs a single job directly via `_run_local_job(..., workers=1)`, or for multiple jobs launches `ProcessPoolExecutor(max_workers=min(len(plan.commands), available_cpus(fallback=4)))` to run `_run_local_job` in parallel. After all tasks finish, if any raised an exception, formats `\n  job <index>: <last_line(log)> (<log>)` for each failed job with a log and raises `RuntimeError` (chained from the first underlying exception);
     - when `use_cluster=True`, submits a single pending job via `scheduler.main(destination, plan.commands[0], mem, is_test=False)` or submits `2` or more pending jobs in one batch via `scheduler.main_batch(destination, (*command_prefix, *tail), list(numbers), mem, is_test=False)`. `ValueError` exceptions from configuration validation during planning propagate unchanged; exceptions raised during writing or submission are wrapped as `RuntimeError` (UTF-8 decoding failures report unknown submission status and advise checking the cluster queue before retrying; other failures report `RuntimeError(f"Cluster {submission_state} indices []; failed indices {list(numbers)}")` according to whether `RASER_SUBMIT_QUEUE` is non-empty, chained from the underlying exception). After submission succeeds, invokes `submitted(index, job_id)` for each accepted index; if any callback raises `Exception`, continues recording the remaining indices and then raises `RuntimeError` listing all accepted, recorded, and failed indices with their job IDs (chained from the first error; `BaseException` such as `KeyboardInterrupt` propagates unchanged).
4. **Multi-point error summary**: When `_start` raises `Exception`, re-raises immediately if there is only one scan point; if there are multiple, prints the traceback, appends `f"  {folder}: {error!r}"` to `failed`, and continues with the remaining scan points.

### Cluster Script Generation, Submission, and Status Querying

1. **Validating and generating the job plan (`jobs.plan_indexed_jobs`)**: Checks `count > 0` (otherwise raises `ValueError("Indexed job count must be positive")`) and `mem > 0` (otherwise raises `ValueError("Indexed job memory level must be positive")`). Builds `(*command_prefix, *tail, "--job-index", str(index))` for each index in `range(count)` (when `indices is None`) or `indices`, returning an `IndexedJobPlan`; when called with `dry_run=True`, `jobs.run_indexed_jobs` returns this plan directly. Helper `jobs.command_tail(argv, command_prefix, remove_options)` strips the matching prefix, `remove_options` (both `--opt val` and `--opt=val` forms), and `-b`, `--batch`, `--dry-run`.
2. **Resolving the scheduler and resources (`scheduler.resolve_scheduler`, `cluster_resources`)**:
   - `resolve_scheduler()` reads `RASER_SCHEDULER` (`.strip()`; unset or whitespace defaults to `"hep_sub"`, case-sensitive): returns `"hep_sub"`, `"condor"`, or `"slurm"` directly; when `"auto"`, probes `shutil.which` in order `hep_sub` → `condor_submit` → `sbatch` and maps to the backend name, raising `ValueError("Cannot auto-detect a cluster scheduler: none of hep_sub, condor_submit, sbatch found in PATH; set RASER_SCHEDULER explicitly")` if none is found; raises `ValueError(f"Unknown scheduler: {scheduler}")` for any other value;
   - `cluster_resources(batch_level)` first validates `type(batch_level) is int and batch_level > 0` (otherwise raises `ValueError("Batch memory level must be positive")`; on the CLI `-mem > 0` is validated before combining with global `-b` counts, and this validation still runs even when `RASER_CLUSTER_MEMORY_MB` is set), then returns the frozen dataclass `ClusterResources(cpus, memory_mb, walltime_s=None, walltime_raw=None)`:
     - `cpus`: reads `RASER_CLUSTER_CPUS.strip()`; unset or empty defaults to `1`; otherwise must match ASCII positive integer `^[1-9][0-9]*$` (rejecting `0`, signs, and non-ASCII digits) or raises `ValueError(f"Invalid RASER_CLUSTER_CPUS: {raw!r}; expected a positive integer")`;
     - `memory_mb`: reads `RASER_CLUSTER_MEMORY_MB.strip()`; unset or empty defaults to `8000 * batch_level`; otherwise must match `^[1-9][0-9]*$` and overrides memory in $\text{MB}$, or raises `ValueError(f"Invalid RASER_CLUSTER_MEMORY_MB: {raw!r}; expected a positive integer (MB)")`;
     - `walltime_s`: reads `RASER_CLUSTER_WALLTIME.strip()`; unset or empty returns `None` (also retains the stripped string as `walltime_raw` for ceiling-exceeded error messages `<value!r>`); otherwise accepts three formats and parses positive integer seconds (invalid format or total seconds $\le 0$ raises `ValueError(f"Invalid RASER_CLUSTER_WALLTIME: {raw!r}; expected duration like 30m, 2h, 1d, or HH:MM:SS")`): (1) `^([1-9][0-9]*)([smhdSMHD])$`; (2) `^([0-9]+):([0-5][0-9]):([0-5][0-9])$` (`HH:MM:SS`, `HH >= 0`); (3) `^([0-9]+)-([0-1]?[0-9]|2[0-3]):([0-5][0-9]):([0-5][0-9])$` (`D-HH:MM:SS`).
3. **Planning single and batch cluster jobs (`scheduler.plan_job`, `plan_batch`)**:
   - string commands are split via `shlex.split`, sequence commands cast each item via `str`; output directory is `directory = project_path(destination_subfolder, "jobs")`; overlong basenames share `_clip_name` (when UTF-8 length `> 200` bytes, takes the first `16` hex digits of SHA-256 of the full name as `digest`, truncates the prefix to `183` UTF-8 bytes via `decode("utf-8", errors="ignore")`, and forms `<prefix>_<digest>`);
   - single-job `plan_job(destination_subfolder, command, batch_level, *, group=None)`: validates non-empty `_tokens(command)` (otherwise raises `ValueError("Batch worker command must contain tokens")`) and calls `cluster_resources(batch_level)` and `resolve_scheduler()`; sets `command_name = _clip_name("_".join(command_tokens).replace("/", "_"))`, `job_file = directory / f"{command_name}.job"`, and `worker = ("raser", *command_tokens)`:
     - `"hep_sub"`: obtains `group_name = group or grp.getgrgid(os.stat(".").st_gid)[0]`, builds in fixed order `("hep_sub", "-o", str(directory), "-e", str(directory), str(job_file), "-mem", str(memory_mb), "-g", group_name)`, then appends `("-cpu", str(cpus))` when `cpus > 1`, then appends `("-wt", tier)` mapped upward with inclusive `<=` via the `hep_sub` walltime caps when `walltime_s is not None` (raising `ValueError` with `walltime_raw` above `2592000 s`), returning `ClusterJobPlan`;
     - `"condor"`: resolves `+JobFlavour`—when `"RASER_CONDOR_JOB_FLAVOUR" in os.environ`, strips it: empty omits `+JobFlavour` (skipping the `walltime_s` flavour ceiling check), while non-empty is validated case-sensitively against `_ALLOWED_CONDOR_FLAVOURS` (otherwise raising `ValueError(f"Unknown HTCondor job flavour: {flavour}")`); when the key is absent from `os.environ`, maps `walltime_s` upward with inclusive `<=` via the `condor` walltime caps when set (raising `ValueError` with `walltime_raw` above `604800 s`), or defaults to `"workday"`. Also parses `RASER_CONDOR_EXTRA` via `splitlines()` (handling `\r\n`/`\n`), stripping each line and dropping blank or `#`-prefixed lines; any line matching `^queue\b` (case-insensitive) raises `ValueError("RASER_CONDOR_EXTRA must not contain a queue directive")`; if any line matches `^getenv\s*=` (case-insensitive), the default `getenv = True` is omitted, and all filtered, stripped extra lines are inserted in original order before `queue` (without deduplicating other keys). Sets `submit_file = directory / f"{command_name}.sub"` and `submit_command = ("condor_submit", str(submit_file))`, and builds `submit_description` without a trailing newline using `directory.resolve()` and `job_file.resolve()` for `executable`/`output`/`error`/`log`, `request_cpus = <cpus>`, `request_memory = <memory_mb>`, default `getenv = True`, optional `+JobFlavour`, optional extra lines, and `queue`, returning `ClusterJobPlan`;
     - `"slurm"`: ignores `group` without calling `grp.getgrgid` and generates no `.sub` file (`submit_file=None`, `submit_description=None`). Reads `RASER_SLURM_PARTITION`, `RASER_SLURM_ACCOUNT`, and `RASER_SLURM_QOS` (stripped to `val`; omitted when empty; any whitespace inside a non-empty value raises `ValueError(f"Invalid {name}: {val!r}; must not contain whitespace")`), and parses non-empty `RASER_SLURM_EXTRA` with `shlex.split(raw, comments=True)` (quoting errors raise `ValueError(f"Invalid RASER_SLURM_EXTRA: {exc}")`; any token matching `^(--array(=|$)|-a)` case-sensitively raises `ValueError("RASER_SLURM_EXTRA must not contain --array/-a")`, and any token matching `^(--clusters?(=|$)|-M)` raises `ValueError("RASER_SLURM_EXTRA must not contain --clusters/-M")` so cross-cluster submissions cannot diverge from default `squeue` queries; all other options such as `-A` or `--export` are passed through in order without filtering or deduplication). Using `directory.resolve()` and `job_file.resolve()`, builds in fixed order `("sbatch", "--parsable", f"--job-name={command_name}", f"--output={abs_dir}/{command_name}.%j.out", f"--error={abs_dir}/{command_name}.%j.err", f"--cpus-per-task={cpus}", f"--mem={memory_mb}M")`; appends zero-padded `--time=HH:MM:SS` (`< 86400 s`, e.g. `2h` → `02:00:00`) or unpadded-day `--time=D-HH:MM:SS` (`>= 86400 s`, e.g. `36h` → `1-12:00:00`) when `walltime_s is not None`; appends optional `--partition=...`, `--account=...`, `--qos=...`, `RASER_SLURM_EXTRA` tokens in order, and finally `str(abs_job)`, returning `ClusterJobPlan`;
   - multi-job `plan_batch(destination_subfolder, shared_command, indices, batch_level, *, group=None)`: validates non-empty `shared_tokens = _tokens(shared_command)` (otherwise raises `ValueError("Batch worker command must contain tokens")`) containing neither `--job-index` nor any `--job-index=` token (otherwise raises `ValueError("Batch shared command must not contain --job-index")`), and validates non-empty `indices` with every item satisfying `type(idx) is int and idx >= 0` and no duplicates (otherwise raises `ValueError("Batch job indices must be unique non-negative integers")`), preserving input order as `ordered = tuple(indices)` (a single-element sequence is allowed when called directly); runs the same resource and scheduler checks as `plan_job`. Computes `base = "_".join(shared_tokens).replace("/", "_")`, `idx_digest = sha256(",".join(map(str, ordered)).encode("utf-8")).hexdigest()[:12]`, `batch_name = _clip_name(f"{base}_batch_{idx_digest}")`, `job_file = directory / f"{batch_name}.job"`, `shared_worker = ("raser", *shared_tokens)`, and initial `job_ids={}`:
     - `"hep_sub"`: appends `("-n", str(len(ordered)), "-argu", "%{ProcId}")` after the same ordered single-job resource flags (including optional `-cpu`, `-wt`), returning `ClusterBatchPlan(..., index_mode="proc_id")`;
     - `"condor"`: sets `submit_file = directory / f"{batch_name}.sub"` and `submit_command = ("condor_submit", str(submit_file))`, builds `submit_description` without a trailing newline with absolute `executable`, `arguments = $(job_index)`, `output = .../<batch_name>.job_$(job_index).$(ClusterId).out`, `error = .../<batch_name>.job_$(job_index).$(ClusterId).err`, `log = .../<batch_name>.$(ClusterId).log`, the same resource/environment/extra lines, and `queue job_index from (\n<indices in ordered, one per line>\n)`, returning `ClusterBatchPlan(..., index_mode="direct")`;
     - `"slurm"`: likewise ignores `group` without calling `grp.getgrgid` and generates no `.sub` file (`submit_file=None`, `submit_description=None`). Compacts `sorted(ordered)` into a comma-separated Slurm array spec of contiguous ranges (e.g., `(1, 4, 5, 6, 9)` → `"1,4-6,9"`, two adjacent items `(0, 1)` → `"0-1"`), builds `sbatch --parsable` in the same fixed order with `f"--job-name={batch_name}"`, `f"--output={abs_dir}/{batch_name}.job_%a.%A.out"`, and `f"--error={abs_dir}/{batch_name}.job_%a.%A.err"`, inserts `f"--array={spec}"` after optional `--partition`/`--account`/`--qos` and before `RASER_SLURM_EXTRA` and `str(abs_job)`, and returns `ClusterBatchPlan(..., index_mode="slurm_array")`.
4. **Generating worker-node scripts (`scheduler.worker_script`, `batch_worker_script`)**:
   - `worker_script(worker_command, route: str | None)` and `batch_worker_script(plan: ClusterBatchPlan, route: str | None)` both receive `route = os.environ.get("RASER_ENV_ROUTE") or None` explicitly from callers (such as `main`/`main_batch`) and do not re-read `RASER_ENV_ROUTE` internally; both return strings without a trailing newline (`gen_job` appends `\n`), escaping all paths and commands via `shlex.quote`/`shlex.join`, without `exec`;
   - immediately after `#!/bin/bash` and before sourcing any environment setup script, `batch_worker_script` captures and validates the task index (from `$1` or `$SLURM_ARRAY_TASK_ID` depending on `index_mode`) into `raser_job_index` and runs `set --` to clear positional parameters (preventing argument-less `. env/setup.sh` from interpreting or mutating positional parameters; unknown `index_mode` raises `ValueError(f"Unknown batch index mode: {plan.index_mode!r}")`):
     - `"direct"` (`condor`): `raser_job_index=${1:?missing job index}` followed by `[[ "$raser_job_index" =~ ^[0-9]+$ ]] || { echo "invalid job index: $raser_job_index" >&2; exit 2; }`, then `set --`;
     - `"proc_id"` (`hep_sub`): `raser_proc_id=${1:?missing ProcId}` validated with `[[ "$raser_proc_id" =~ ^[0-9]+$ ]] && [ "$raser_proc_id" -lt <N> ] || { echo "invalid ProcId: $raser_proc_id" >&2; exit 2; }`; for contiguous step-1 ranges (including length `1`) with final index $\le 2^{62}$, uses `raser_job_index=$((<start> + 10#$raser_proc_id))`, otherwise writes `raser_job_indices=(<space-separated indices>)` and `raser_job_index=${raser_job_indices[10#$raser_proc_id]}`, then `set --`;
     - `"slurm_array"` (`slurm`): `raser_job_index=${SLURM_ARRAY_TASK_ID:?missing SLURM_ARRAY_TASK_ID}` followed by `[[ "$raser_job_index" =~ ^[0-9]+$ ]] || { echo "invalid SLURM_ARRAY_TASK_ID: $raser_job_index" >&2; exit 2; }`, then `set --`;
   - shared environment preamble:
     - records `raser_x11_sources` (`/tmp/.X11-unix`, `/tmp/.X11-unix/`, `$HOME/.Xauthority`, `${XDG_RUNTIME_DIR:-}`, `${XAUTHORITY:-}`, `${APPTAINERENV_XAUTHORITY:-}`, `${SINGULARITYENV_XAUTHORITY:-}`);
     - runs `unset` on `_WORKER_UNSET`, exports `RASER_CLUSTER_JOB=1` and `RASER_CALL_PATH=<calling_folder().absolute()>`, exports `RASER_PROJECT_PATH=<project_root().absolute()>` and `RASER_COMPONENT_PATH=<resolved_component_path_env(...)>` when non-empty, exports every non-`None` entry from `scheduler_env_snapshot()` in return order as `export KEY=<shlex.quote(val)>`—regardless of the active backend, `scheduler_env_snapshot()` returns a `dict[str, str | None]` with all `11` keys: `RASER_SCHEDULER` (calling `resolve_scheduler()` when stripped value is non-empty, falling back to stripped raw value on `ValueError`, else `None`), `RASER_CLUSTER_CPUS`/`RASER_CLUSTER_MEMORY_MB`/`RASER_CLUSTER_WALLTIME`/`RASER_SLURM_PARTITION`/`RASER_SLURM_ACCOUNT`/`RASER_SLURM_QOS` (`.strip() or None`), `RASER_CONDOR_JOB_FLAVOUR` (`.strip()` when present in `os.environ` including `""`, else `None`), `RASER_CONDOR_EXTRA`/`RASER_SLURM_EXTRA` (raw value when `.strip()` is non-empty, else `None`), and `RASER_EMISSION_CACHE` (resolved to an absolute path from `calling_folder()` when `.strip()` is non-empty, else `None`)—and exports non-empty `RASER_RESUBMIT_DEPTH` so automatic cluster resumes retain scheduling context and recursion depth even under `getenv = False` or `--export=NONE`;
     - filters entries in `_WORKER_BIND_VARIABLES` whose source `${raser_bind%%:*}` matches `raser_x11_sources` and re-exports them;
     - when `REPO_ROOT is not None` (source tree), runs `cd <REPO_ROOT> || exit 1` and sources `env/setup_cvmfs.sh <route> || exit $?` (when `route` is non-empty) or `env/setup.sh || exit $?` (when `route` is `None` or empty); in all cases, returns to the submission working directory `cd <os.getcwd()> || exit 1` before running the command;
   - final execution line: single-job scripts run `shlex.join(worker_command)`; batch scripts run `shlex.join(plan.shared_worker_command) + ' --job-index "$raser_job_index"'`.
5. **Writing to disk and submitting (`scheduler.main`, `main_batch`, `gen_job`, `submit_job`, `submit_batch`)**:
   - when `is_test=True`, `main(destination_subfolder, command, batch_level, is_test=False)` and `main_batch(destination_subfolder, shared_command, indices, batch_level, is_test=False)` print `# <job_file>`, the script body, (if `submit_file` is present) `# <submit_file>` and the description body, and `shlex.join(submit_command)` to stdout, returning the plan without writing or submitting;
   - when `is_test=False`, `gen_job` creates parent directories, writes `.job` in UTF-8 (with trailing newline), and sets permissions `0o755`; if `submit_file` is present, writes `submit_description + "\n"` in UTF-8 to `.sub`;
   - `submit_job(plan)` / `submit_batch(plan)` checks `RASER_SUBMIT_QUEUE`: when non-empty, resolves `calling_folder() / Path(queue).expanduser()` (creating parent directories if needed), appends `shlex.join(plan.submit_command) + "\n"`, and returns `None` (single job) or `{idx: None for idx in plan.indices}` (batch); when unset, calls `subprocess.run(plan.submit_command, shell=False, check=True, capture_output=True, text=True, encoding="utf-8")` (wrapping UTF-8 decode errors or other execution-time `ValueError`s as `RuntimeError`), prints `result.stdout` verbatim, and extracts the job ID: when `plan.submit_command[0] == "sbatch"`, takes the last stripped line matching `^([0-9]+)(?:;[^\s;]+)?$` as `JobId`; otherwise takes the first match of `re.search(r"submitted to cluster (\d+)", result.stdout)` as `ClusterId`. Single-job returns that `ClusterId`/`JobId` (`None` if unmatched); batch returns `{idx: None for idx in plan.indices}` if unmatched, or `{idx: f"{job_id}_{idx}" for idx in plan.indices}` when `plan.index_mode == "slurm_array"` and `{idx: f"{cluster_id}.{pos}" for pos, idx in enumerate(plan.indices)}` otherwise; `main` and `main_batch` both return a new plan populated via `dataclasses.replace` (`ClusterBatchPlan` is a shallow-frozen dataclass whose `job_ids` remains a mutable `dict`).
6. **Atomically writing submission records (`workflow._note_submitted`)**: Returns immediately when `job is None` or `not names`. Otherwise formats the JSON line `{"job": <job>, "time": "<YYYY-MM-DD HH:MM:SS>", "generation": <generation or null>, "slices": [...]}` (with `"run_id"` included when `run_id` is set) plus newline, named via `_submitted(<run_folder>, <index>, <first_slice>, <generation or run_id>)` (because `--seed` is bounded to $[0, 2^{63}-1]$, both final and `<record_name>.<pid>.part` names stay below `NAME_MAX = 255` bytes), writes the temporary file, and atomically replaces the target via `os.replace(part, path)`.
7. **Batch-querying cluster job liveness (`scheduler.alive_jobs`, `job_alive`)**:
   - `alive_jobs()` selects `["hep_q", "-u", getpass.getuser()]`, `["condor_q", "-af", "ClusterId", "ProcId"]`, or `["squeue", "-u", getpass.getuser(), "-h", "-r", "-o", "%i"]` via `resolve_scheduler()` and runs a subprocess with strict UTF-8 (`encoding="utf-8"`) and `timeout=120`. Returns `None` on `OSError`, `KeyError`, `ValueError` (including `UnicodeDecodeError` and failed `"auto"` detection), `subprocess.TimeoutExpired`, or non-zero exit code (never treating corrupt output as an empty queue);
   - otherwise splits each line into whitespace tokens (without filtering by job state column; skipping blank lines, headers, `19 jobs; ...` summary lines, malformed tokens like `123.0.1` or `123abc`, and non-ASCII digits):
     - first token matches `^[0-9]+\.[0-9]+$` (e.g. `85284262.0` from `hep_q`): adds the full token to `procs` and the prefix before `"."` to `clusters`;
     - line has exactly one token matching `^[0-9]+_[0-9]+$` (e.g. `4800102_4` from `squeue -h -r -o %i`): adds the full token to `procs` and the prefix before `"_"` to `clusters`;
     - line has exactly two tokens and both match `^[0-9]+$` (`condor_q -af ClusterId ProcId`): adds `<c>.<p>` to `procs` and `<c>` to `clusters`;
     - line has exactly one token matching `^[0-9]+$` (compatible with single-column `ClusterId` or single Slurm `JobId` output): adds it to `clusters`;
     - all other lines are ignored, returning the frozen dataclass `LiveJobs(clusters=frozenset(...), procs=frozenset(...))`;
   - `LiveJobs.contains(job_id)`: checks `str(job_id) in self.procs` when `"."` or `"_"` is in `str(job_id)`, else checks `str(job_id) in self.clusters`;
   - `job_alive(job_id, *, live=None)`: calls `alive_jobs()` when `live` is not provided, returns `None` if the snapshot is `None`, and otherwise returns `live.contains(str(job_id))`.

### Single-Job Execution and Automatic Cluster Resume

1. On entry to `workflow._run_job`, a job takes the lock `batch/job_<index>.<tag>.lock` (`batch/job_<index>.lock` when untagged) for `--generation` or `--run-id`. The job checks its tag against both `run.<tag>.json` and the current `run.json`. It exits if the tag or either record is missing or the tags differ, even if the old record remains. Otherwise it runs the requested stages in dependency order and skips completed stages.
2. A sliced job prints `f"{JOB_ENDED}: {','.join(wanted)}"`. Each job removes only its own generation's or `run_id`'s submission records for completed stages. The job takes the waiting-list lock beside the run folder, then the views lock if there is a generation. Under these locks it rereads `run.json`, checks the run identity and job index, and writes `job_<index>.done` only if the job is complete and still current. A command changing the `run_id` of a run without views clears the previous whole-job marks and switches `run.json` under the same waiting-list lock. This clears any mark the old job wrote before the switch and prevents it from writing one afterwards.
   A superseded job prints `<run_folder>: <tag> is no longer the run there (<tag> is): the job starts no command` and exits. A current job releases the waiting-list and views locks (while still holding its own job lock) before calling `_start_again(..., progress=<whether requested stages were newly completed>)`. Its resumed command carries `--seed-folder <seed_label>` and `--generation <generation>`. On the cluster a job with a generation then follows the run record for publication. It writes only the views of that generation if publication was not requested, calls analysis when required, and otherwise calls `publish_latest`.
3. **Automatic cluster resume (`_start_again` and `_run_again`)**:
   - returns immediately if `RASER_CLUSTER_JOB` is unset or `progress` is false;
   - reads the recursion depth `depth = int(os.environ.get("RASER_RESUBMIT_DEPTH", "0"))` and checks the tag again when reading the waiting list and removing an entry. If the tag has changed, the job stops and leaves the new list intact.
   - **External waiting commands**: Reads each waiting command's tokens in turn: skips legacy entries lacking `"generation"` with a notice; if `depth >= 8`, prints `not starting raser <words>: <depth> starts deep`; otherwise merges any recorded `RASER_CALL_PATH`, `RASER_COMPONENT_PATH`, and `scheduler_env` into `overrides`, calls `_run_again(words, entry["cwd"], depth, entry.get("project"), env_overrides=overrides or None)`, and removes the entry from the waiting list when it returns `True`;
   - **This experiment's command**: If an original command is recorded, first checks `depth >= <number of stages in the chain>` and prints `not starting the command again: <depth> starts deep, as many as the slices of the chain` and returns if reached; otherwise calls `_run_again(<original command tokens>, <original working directory>, depth, <current RASER_PROJECT_PATH>)`;
   - `_run_again(words, cwd, depth, project, env_overrides=None)` prints `starting the command again: raser <words>`, sets `RASER_RESUBMIT_DEPTH` to `str(depth + 1)` in the subprocess environment, sets `RASER_PROJECT_PATH` to `project` when it is given and removes `RASER_PROJECT_PATH` from the environment when it is not, applies `env_overrides` (setting non-None values and popping None values), and loops over `attempt` $\in \{0, 1, 2, 3\}$: sleeps `time.sleep(30)` before any retry after the first attempt, spawns a `raser` subprocess in `cwd` (`check=False`), and returns `True` immediately on exit code `0`; if all `4` attempts return non-zero, prints `the command did not start again in 4 tries: give it again when the jobs it waits for are done` and returns `False`.

## Software Implementation

### Module and Function Responsibilities

- `src/raser/lifecycle/jobs.py`: Plan construction for indexed jobs, trailing CLI option stripping, and local/cluster batch dispatch. `command_tail` strips the command prefix, `--batch`/`--dry-run`, and specified options; `plan_indexed_jobs` validates job count and memory tier to build `IndexedJobPlan`; `_run_local_job` and `last_line` handle subprocess execution, dual terminal/log writing, and extracting Python exception summaries while skipping trailing C++ lines; `run_indexed_jobs` submits to the cluster via `scheduler.main` (single job) or `scheduler.main_batch` (multi-job batch), or executes locally in parallel via `ProcessPoolExecutor` according to `use_cluster`, summarizing failed jobs.
- `src/raser/lifecycle/scheduler.py`: Cluster job directory resolution, backend and resource parsing, single-job/batch script generation, scheduler submission, and batch-snapshot live status querying (at most one external scheduler query per pass in steady state). `resolve_scheduler`, `cluster_resources`, and `scheduler_env_snapshot` resolve backends/resources and capture resume environment snapshots; `job_dir` resolves `<experiment>/jobs/`; `plan_job`/`plan_batch` build single-job and batch plans; `worker_script`/`batch_worker_script`/`gen_job` generate and write worker scripts; `submit_job`/`submit_batch` handle host queueing or scheduler submission; `main`/`main_batch` coordinate planning, previewing, writing, and submission; `alive_jobs`/`job_alive` run live status queries and match `ClusterId.ProcId`, `JobId_TaskId`, and legacy single-job IDs; `run_cmd` provides generic external command preview and execution.
- `src/raser/lifecycle/workflow.py` (job scheduling, locking, logging, and resume portion): `Running` and `_lock` implement non-blocking file locking; `_make_shared` and `make_shared` deduplicate and trigger missing device field solves; `_start`, `_logged` (`_Both`), and `_own_process` implement three-way launching; `_run_job` executes a single job and prints `JOB_ENDED`; `_note_submitted` and `_not_submitted` manage atomic submission-record writes and login-node resubmission decisions; `_start_again`, `_run_again`, and `waited_for_by` implement automatic cluster relaunch and external waiting lists.

### Core Data Structures

| Data structure | Defined in | Field | Type | Unit | Meaning |
| --- | --- | --- | --- | --- | --- |
| `IndexedJobPlan` | `jobs.py` | `commands` | `tuple[tuple[str, ...], ...]` | None | Full command token tuple for each indexed job (ending with `--job-index <index>`) |
| `IndexedJobPlan` | `jobs.py` | `backend` | `str` | None | Execution backend, `"cluster"` or `"local"` |
| `IndexedJobPlan` | `jobs.py` | `destination` | `str` | None | Subdirectory name owning the job script directory: `"."` for an application experiment (including a stage command run on an application folder), with the scripts in `<application folder>/jobs/`; otherwise the first command word |
| `IndexedJobPlan` | `jobs.py` | `memory_level` | `int` | tiers (`8000 MB`) | Memory tier requested for cluster jobs (`as_dict()` exports these four fields) |
| `ClusterJobPlan` | `scheduler.py` | `job_file` | `Path` | None | Path to the generated executable cluster script `<command_name>.job` |
| `ClusterJobPlan` | `scheduler.py` | `worker_command` | `tuple[str, ...]` | None | Command tokens `("raser", *command_tokens)` executed on the worker node |
| `ClusterJobPlan` | `scheduler.py` | `submit_command` | `tuple[str, ...]` | None | Scheduler submission command tokens (`hep_sub ...`, `condor_submit ...`, or `sbatch ...`) |
| `ClusterJobPlan` | `scheduler.py` | `submit_file` | `Path \| None` | None | Path to HTCondor's `<command_name>.sub` (`None` for `hep_sub` and `slurm`) |
| `ClusterJobPlan` | `scheduler.py` | `submit_description` | `str \| None` | None | Contents of the `.sub` file (`None` for `hep_sub` and `slurm`) |
| `ClusterJobPlan` | `scheduler.py` | `job_id` | `str \| None` | None | Cluster job ID returned by the scheduler (`None` when unsubmitted, queued, or unmatched; omitted by `as_dict()`) |
| `ClusterResources` | `scheduler.py` | `cpus`, `memory_mb`, `walltime_s`, `walltime_raw` | `int`, `int`, `int \| None`, `str \| None` | cores, $\text{MB}$, $\text{s}$, None | Frozen dataclass; parsed per-job cluster resource request (`walltime_raw` keeps the stripped raw duration string for ceiling-exceeded errors) |
| `ClusterBatchPlan` | `scheduler.py` | `job_file`, `shared_worker_command`, `indices`, `index_mode`, `submit_command`, `submit_file`, `submit_description`, `job_ids` | `Path`, `tuple[str, ...]`, `tuple[int, ...]`, `str`, `tuple[str, ...]`, `Path \| None`, `str \| None`, `dict[int, str \| None]` | None | Shallow-frozen dataclass; multi-job batch submission plan and per-index job ID mapping (`index_mode` is `"direct"`, `"proc_id"`, or `"slurm_array"`; `job_ids` starts as `{}` and is populated via `replace` with `"<ClusterId>.<ProcId>"`, `"<JobId>_<job_index>"`, or `None`, while the dict contents remain mutable; `as_dict()` converts `Path` to `str` and `tuple` to `list`, exporting all non-`None` fields except `job_ids`) |
| `LiveJobs` | `scheduler.py` | `clusters`, `procs` | `frozenset[str]`, `frozenset[str]` | None | Snapshot of live cluster/job IDs and `ClusterId.ProcId`/`JobId_TaskId` values from one `alive_jobs()` call, providing `contains(job_id)` |
| `Running` | `workflow.py` | Inherits from `SystemExit` | Exception class | None | Raised when a lock is held by another process; exits after printing one occupancy message line |
| `_Both` | `workflow.py` | `stream`, `log` | Text streams | None | Dual-write proxy writing simultaneously to the terminal stream and job log in current-process mode |

## Interface

### Options and Environment Variables

The only job and cluster parameters configurable by users are the command-line options and environment variables listed below. All other parameters (see the Built-in Constants table above and the `12`-character batch index digest) are hardcoded in the code.

| Option or key | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `-s`, `--jobs` | None (treated as `1`) | jobs | Number of parallel jobs per scan point, with job indices `0` through `<count> - 1` |
| `--dry-run` | Off | None | Prints only the scan points, stages, and job statuses to be run and returns immediately; for `raser field <experiment_folder>`, prints whether each device field is `ready`, `to be made`, or why it cannot be made |
| `-b`, `--batch` (subcommand option) | Off | None | Submits pending jobs to the cluster; submits job `0` when `-s` is omitted |
| `-b`, `--batch` (top-level global option) | `0` (count) | tiers (`8000 MB`) | Placed before the subcommand, stackable as `-b`, `-bb`, `-bbb`, etc.; enables cluster submission with memory tier $\max(\text{-mem},\, \text{count})$ |
| `-mem` | `1` | tiers (`8000 MB`) | Memory tier requested per cluster job; must be a positive integer; requests $8000 \times \text{tier}\ \text{MB}$ unless overridden by `RASER_CLUSTER_MEMORY_MB` |
| `-t`, `--test` (top-level global option) | Off | None | May only be placed before the subcommand; takes effect when given together with `-b`/`--batch`, whether that `-b` is before or after the subcommand: checks and previews submission details only, writing no script and submitting none; exits with an error when given without `-b` |
| `RASER_SCHEDULER` | `"hep_sub"` | None | Cluster scheduler backend: `"hep_sub"` (invokes `hep_sub`/`hep_q`), `"condor"` (invokes `condor_submit`/`condor_q`), `"slurm"` (invokes `sbatch`/`squeue`), or `"auto"` (auto-detects `hep_sub` → `condor_submit` → `sbatch` in `PATH`; treated as `"hep_sub"` when unset or empty) |
| `RASER_CLUSTER_CPUS` | `"1"` | cores | CPU cores requested per cluster job; must be a positive integer; `hep_sub` passes `-cpu <cpus>` when greater than `1`, `condor` writes `request_cpus = <cpus>`, and `slurm` passes `--cpus-per-task=<cpus>` |
| `RASER_CLUSTER_MEMORY_MB` | Unset | $\text{MB}$ | Exact per-job cluster memory request (positive integer in $\text{MB}$); when non-empty, overrides the $8000 \times \text{tier}\ \text{MB}$ value from `-mem` / `-b` |
| `RASER_CLUSTER_WALLTIME` | Unset | duration | Per-job cluster walltime limit accepting `<positive_int><s\|m\|h\|d>`, `HH:MM:SS`, or `D-HH:MM:SS`; mapped upward to `hep_sub -wt test/short/mid/long`, to the `7` `+JobFlavour` tiers under `condor` when `RASER_CONDOR_JOB_FLAVOUR` is unset, or formatted directly as `--time=HH:MM:SS` / `--time=D-HH:MM:SS` under `slurm` |
| `RASER_CONDOR_JOB_FLAVOUR` | `"workday"` | None | Effective only under the `condor` backend (including `"auto"` resolving to `condor`): defaults to `"workday"` when both it and `RASER_CLUSTER_WALLTIME` are unset; setting `""` explicitly omits `+JobFlavour` (for non-CERN sites); an explicit non-empty value takes precedence over `RASER_CLUSTER_WALLTIME` and must be one of `"espresso"`, `"microcentury"`, `"longlunch"`, `"workday"`, `"tomorrow"`, `"testmatch"`, `"nextweek"` |
| `RASER_CONDOR_EXTRA` | Unset | None | Effective only under the `condor` backend: newline-separated extra `.sub` lines (stripped per line, ignoring blank and `#`-comment lines) inserted in original order before `queue`; `queue` directives are forbidden; if it explicitly sets `getenv = ...`, the default `getenv = True` is omitted |
| `RASER_SLURM_PARTITION` | Unset | None | Effective only under the `slurm` backend: selects partition `--partition=<value>` (stripped; non-empty values must not contain whitespace) |
| `RASER_SLURM_ACCOUNT` | Unset | None | Effective only under the `slurm` backend: selects billing account `--account=<value>` (stripped; non-empty values must not contain whitespace) |
| `RASER_SLURM_QOS` | Unset | None | Effective only under the `slurm` backend: selects quality of service `--qos=<value>` (stripped; non-empty values must not contain whitespace) |
| `RASER_SLURM_EXTRA` | Unset | None | Effective only under the `slurm` backend: extra `sbatch` CLI flags parsed via `shlex.split(raw, comments=True)` (such as `--constraint=el9 --gres=gpu:1`), inserted before the job script path; `--array`/`-a` and `--clusters`/`-M` are forbidden |
| `RASER_EMISSION_CACHE` | Unset | path | Shared emission block cache root (see [Deposit Stage](../stages/deposit.md)); when non-empty, cluster job scripts export it as an absolute path resolved from `calling_folder()` |
| `RASER_ENV_ROUTE` | Unset | None | Read only when submitting cluster jobs from a source tree: if non-empty (e.g., `conda`, `ubuntu`, `el9`), the script runs `. env/setup_cvmfs.sh <route>`; if unset or empty, it runs `. env/setup.sh` |
| `RASER_SUBMIT_QUEUE` | Unset | None | Path to the host submission queue file (automatically set by the `raser` wrapper in `env/setup.sh` on the SIF route); relative paths resolve from the folder the command was given in; when non-empty, appends submission commands to this file for host submission and skips recording the original command |
| `RASER_CLUSTER_JOB` | Unset | None | Automatically exported as `"1"` by cluster job scripts to indicate execution on a cluster worker node; enables automatic resume after job completion and skips jobs with existing submission records; normally set automatically by the program |
| `RASER_RESUBMIT_DEPTH` | `"0"` | levels | Current recursion depth of automatic cluster command relaunches, incremented by `1` per level; normally set automatically by the program |

When dispatching jobs, the main command also passes the hidden internal options `--job-dir <run folder>`, `--job-index <job>` and `--generation <generation>` or `--run-id <run_id>` to isolate per-run records. Both dry runs and job execution resolve a relative `--job-dir` from the calling folder.

### Files Read and Written

- **Nodes**: Jobs write each stage's results into `<experiment>/nodes/<stage>/<node_id>/`; half-written nodes carry a `.part` suffix and are renamed to their final names upon completion. Each node is locked individually. See [Slices and Reruns](slices.md) for nodes and `node.json`.
- **Job logs**: One plain-text log per job recording stdout and stderr (current-process mode contains only Python-layer output and tracebacks). After finishing all requested stages, the job prints `raser: the job ran its slices: <comma-separated stage names>` at the end; on local job failure, `jobs.last_line` reads the summary from it.
- **Submission records**: JSON written after direct cluster submission obtains a job ID, `batch/<first_slice>_<job>.<generation>.submitted` (`batch/<first_slice>_<job>.<run_id>.submitted` for a run without view generations, or legacy `batch/<slice>_<job>.submitted`), containing `"job"` (`"<ClusterId>"`/`"<JobId>"` for single-job, `"<ClusterId>.<ProcId>"` for `hep_sub`/HTCondor batch, or `"<JobId>_<job_index>"` for Slurm batch submissions), `"time"` (local time formatted as `YYYY-MM-DD HH:MM:SS`), `"generation"` (the generation or `null`, plus `"run_id"` when present), and `"slices"` (list of covered slices). Written atomically via `<record_name>.<pid>.part`; cleared by the finishing job for its own tag, and by tag-switching commands, login-node reruns, or `raser status` as described above.
- **`<experiment>/jobs/<command_name>.job` and `<batch_name>.job`**: UTF-8 executable bash scripts (mode `0o755`) written by `scheduler.gen_job`, stripping X11 variables, exporting absolute path variables, activating the environment and returning to the submission directory before executing `raser` (batch scripts resolve the real `--job-index` from their argument or `$SLURM_ARRAY_TASK_ID`).
- **`<experiment>/jobs/<command_name>.sub` and `<batch_name>.sub`**: UTF-8 HTCondor submission descriptions written by `scheduler.main` / `main_batch` only under the `condor` backend, recording absolute paths, CPU/memory requests, `getenv`, optional `+JobFlavour`, optional extra lines, and `queue` (`queue job_index from (...)` for multiple jobs).
- **`<experiment>/jobs/<command_name>.out`/`.err`/`.log` and `<batch_name>` batch logs**: Cluster job stdout, stderr, and scheduler event logs (plain text). `hep_sub` writes `.out`/`.err` carrying `ClusterId.ProcId` under `<jobs_dir>` via `-o`/`-e`; `condor` writes `<command_name>.out`/`.err`/`.log` for single jobs, or `<batch_name>.job_<index>.<ClusterId>.out`/`.err` plus a shared `<batch_name>.<ClusterId>.log` for batch jobs; `slurm` writes `<command_name>.<JobId>.out`/`.err` for single jobs, or `<batch_name>.job_<index>.<ArrayJobId>.out`/`.err` for batch array jobs.
- **Queue file pointed to by `RASER_SUBMIT_QUEUE`**: UTF-8 text appended by `scheduler.submit_job` / `submit_batch`, one `shlex.join`-escaped scheduler submission command per line, submitted line by line by the host `raser` wrapper after the container exits.

See [Experiments, Scan Points, and Seeds](experiments.md) and [Slices and Reruns](slices.md) for `config.json` and `points.json`.
