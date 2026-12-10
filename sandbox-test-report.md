# Docker 沙箱真实容器测试报告

- 生成时间：2026-12-07 20:26:13
- Docker Server：29.6.2
- 镜像：`python:3.12-slim`
- 网络模式：`none`（测试用）

## 结果汇总

| 用例 | 结果 | 说明 |
| --- | --- | --- |
| prepare() | PASS | docker info + image present, 0.35s |
| basic command | PASS | echo returns expected text |
| python availability | PASS | python3 inside image |
| mount write (container->host) | PASS | file visible on host: True |
| mount read (host->container) | PASS | host file visible in container |
| network isolation (--network none) | PASS | outbound TCP to 8.8.8.8:53 blocked |
| exit code propagation | PASS | container exit code forwarded |
| timeout + cleanup | PASS | killed on timeout, no leftover containers (leftover='') |
| memory limit (--memory 64m) | INFO | allocating 256MB under 64m limit -> OOM-killed |

## 详细输出

### prepare()
结果：PASS

### basic command
结果：PASS
```
exit code: 0
hello-from-sandbox
```

### python availability
结果：PASS
```
exit code: 0
Python 3.12.16
```

### mount write (container->host)
结果：PASS
```
exit code: 0
container-wrote
```

### mount read (host->container)
结果：PASS
```
exit code: 0
host-data
```

### network isolation (--network none)
结果：PASS
```
exit code: 1
[stderr]
Traceback (most recent call last):
  File "<string>", line 1, in <module>
  File "/usr/local/lib/python3.12/socket.py", line 865, in create_connection
    raise exceptions[0]
  File "/usr/local/lib/python3.12/socket.py", line 850, in create_connection
    sock.connect(sa)
OSErr
```

### exit code propagation
结果：PASS
```
exit code: 7
(no output)
```

### timeout + cleanup
结果：PASS
```
Error: command timed out after 5s (sandbox container killed).
```

### memory limit (--memory 64m)
结果：INFO
```
exit code: 137
[stderr]
Killed
```
