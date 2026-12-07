# Aiofox Web UI

`aiofox web` 的界面，基于开源模板 [Art Design Pro](https://artd.pro)（MIT 许可；模板的出处和每个开源包的许可见 [NOTICE](./NOTICE)）。

```shell
pnpm install                        # 按 pnpm-lock.yaml 安装（Node.js 20.19+，pnpm）
pnpm dev                            # 开发服务器：接口代理到本机正在运行的 aiofox web（8090）
pnpm lint && pnpm lint:stylelint    # ESLint、样式检查
pnpm build                          # 类型检查后构建到 ../aiofox/libs/webui/static/，产物提交进仓库
```

功能说明、设置和接口见 [doc/webui.md](../doc/webui.md)，开发约定见其中第 8 节。
