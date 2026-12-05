# T3 Code 客户端补丁清单说明

原本地未跟踪补丁文件 `t3-v0.1.11-magpie-thread-quota.patch` 已迁移至独立私有补丁仓库 [hikki-fan/t3code-patches](https://github.com/hikki-fan/t3code-patches) 统一版本化管理，并按锁定提交与 SHA-256 校验值登记于 [MANIFEST.json](./MANIFEST.json)。

## 锁定参考

- **补丁仓库**：`https://github.com/hikki-fan/t3code-patches`（`main` @ `daafe10fa2fd26a10fad9ee7082c94fd3bf78cdb`）
- **上游客户端同步提交**：`https://github.com/hikki-fan/t3code`（`ios17-compat` @ `f0058f728abc049f3640dd7493afd2a023787df3`，基线 `21213322cbd816880a0cbe87b03de19488f362d3`）
- **历史归档补丁**：`legacy/0.1.11/magpie-thread-quota.patch`（SHA-256 `3131875a10fea0e37e408a9e89d885095d67a444dbc28bdfcd4215754aa3b635`）已内置于运行版本 `0.1.11-magpie-composer`，校验与新系列应用均不重复打该文件。

## 使用提示

在拉取锁定提交 `daafe10fa2fd26a10fad9ee7082c94fd3bf78cdb` 的 `t3code-patches` 后，按需在干净目标源码副本上执行校验：

```sh
./scripts/check-series --target 0.1.11-magpie-composer --source /path/to/0.1.11-clean-snapshot
./scripts/check-series --target ios17-compat --source /path/to/ios17-compat-source
```
