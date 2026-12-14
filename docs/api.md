# 离线接口与复现

执行 python demo.py 生成 data/demo 与 data/sample.json。脚本只创建新目录，拒绝覆盖已有仓库。真实样本请另存文件，在工程目录执行以下命令。

```text
python manage.py analyze <本地完整仓库路径> <UTF-8 JSON 路径>
```

最小格式如下，替换示意 SHA 和字段为同仓库的实际记录。每条仅保留所需证据摘录，避免导入敏感信息。

```json
{
  "repository":"owner/repo",
  "samples":[{
    "issue":1, "pr":2, "merged":true,
    "labels":["bug"], "body":"Fixes #1",
    "sha":"0123456789012345678901234567890123456789",
    "pr_commits":["0123456789012345678901234567890123456789"]
  }]
}
```

issue、pr 必须为不同正整数。labels 为 Issue 标签。body 为 PR 正文证据片段。sha 为本地可读取的完整小写提交哈希，pr_commits 为声明的 PR 提交列表。每批 SHA 不得重复。保留原 JSON 以便对照 source_hash。

只有独立一行关闭语句（如 Closes #1）、merged 为真且列表包含该 SHA 才进入 B 候选。其余为 C 待查。标签精确匹配 bug、enhancement/feature、refactor，冲突或缺失归 other。输入可能含引用或代码块，离线规则不能确认 GitHub 的关闭语义，也不会产生 A。离线未验证仓库归属，不能用此入口直接生成正式实验结论。

| 请求 | 结果 |
|---|---|
| GET / | 最近一次任务和最多 20 条历史入口 |
| GET /?run=1 | 指定任务，合法数字 ID 不存在返回 404 |
| GET /runs/1/files.csv | 成功任务每个文件变更一行，失败或不存在返回 404。空指标保留为空 |

通过管理命令创建任务。页面只读，禁止把本地路径作为 Web 参数。
