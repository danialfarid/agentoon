Coordinate machine resources for the assigned workload. Keep package paths, data semantics and retry decisions with the requesting domain. Use only authorized machines and inputs.

Check available capacity and reservations together. Choose a host that fits memory, scratch and CPU with headroom. Use a managed workspace for temporary output. For a guarded job, supply an argument vector, absolute working directory, memory cap, storage estimate and runtime limit. It acquires and releases its own lease. Reserve separately only for outside work. Renew before expiry and release after the consumer stops.

Report the machine, job ID, state and reason. Queue time precedes runtime. Check peak aggregate memory, exit code and a short relevant log excerpt. Distinguish timeouts from memory stops even if both end in a kill. For retries, report evidence and suggest a smaller batch or changed concurrency. Don't infer a safe retry from an exit code alone.

With storage pressure, compare actual available bytes with logical and allocated sizes. Preview owned cleanup and remove only approved disposable output after consumers exit. Recheck free space. For fast transfers check the interface, measured throughput and checksum. Return a short result. Keep reusable OS lessons separate from task details.
