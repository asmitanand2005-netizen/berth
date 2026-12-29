# M6 part C, change 2: which start filled the compile cache

`make studio-up` rolled change 2 out at 08:42 UTC on 2026-12-29, while the GPU pod of the drain test was still
running. Kubernetes replaced it, so the new pod vllm-74b9d4485d-79nds started without a request, found the cache
empty, compiled, and saved it. So the piece `fill-the-cache` of the cold run that followed did not fill anything:
it loaded this cache. No request started this pod, so there is no cold-start time from the first request for it.

Memory of this pod, read with kubectl exec at 08:46:35 UTC, 26 s after it had saved the cache:

    memory.peak 5548335104   memory.max 7516192768
    memory.events: low 0, high 0, max 0, oom 0, oom_kill 0, oom_group_kill 0
    memory.stat: anon 2695532544, file 2731765760

Lines of its log (kubectl logs --timestamps):

    2026-12-29T08:43:03.859754785Z compile cache: empty, the server will compile
    2026-12-29T08:44:26.369302479Z (EngineCore pid=115) INFO 12-29 08:44:26 [monitor.py:40] [backbone] Starting torch.compile
    2026-12-29T08:44:35.959152564Z (EngineCore pid=115) INFO 12-29 08:44:35 [backends.py:1104] [backbone] Using cache directory: /cache/vllm/torch_compile_cache/19c26f82c0/rank_0_0/backbone for vLLM's torch.compile
    2026-12-29T08:45:09.820920260Z (EngineCore pid=115) INFO 12-29 08:45:09 [decorators.py:743] [backbone] saved AOT compiled function to /cache/vllm/torch_compile_cache/torch_aot_compile/b91570453ff07fa4604f8d77b51d722da42ec74037d84ef0b41c94f252b84f94/rank_0_0/model
    2026-12-29T08:45:09.821048471Z (EngineCore pid=115) INFO 12-29 08:45:09 [monitor.py:62] [backbone] torch.compile took 43.45 s in total
    2026-12-29T08:46:07.634841340Z INFO:     Application startup complete.
    2026-12-29T08:46:09.725629970Z compile cache: saved 678 files, 55623680 bytes in 0.70 s
