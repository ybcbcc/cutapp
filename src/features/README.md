# features 包迁移约定

`features/` 是业务功能模块的新目标位置。旧的 `api/*` 包先继续作为兼容入口，后续按 task 逐个迁移到这里。

每个功能模块建议保持固定结构：

```text
features/<feature_name>/
├── api/
├── schemas/
├── services/
├── repositories/
└── domain/
```

迁移规则：

- 旧 API 路径默认保持不变。
- 旧模块可以先 re-export 新模块，避免一次性改动所有导入点。
- 公共底层能力放到 `core/`，不要放到具体 feature 里。
- feature 内只放和该业务域强相关的编排、schema、domain 和 repository。
