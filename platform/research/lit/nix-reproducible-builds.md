# Nix 与可复现构建 — NixOS Reproducible Builds 官方页面

## 来源
- URL：https://reproducible.nixos.org/
- 访问日期：2026-11-28
- 读取深度：全文（单页，正文很短）

## 原文报告了什么
- 定义：可复现构建是"compiling from the same source on independent infrastructure yields bit-by-bit identical results"。
- 对 Nix 的判断：\"Because a Nix derivation has deterministic references to all of its dependencies, and the build happens in a sandbox, Nix is an excellent starting point for achieving Reproducible Builds.\"
- 紧接着的限定：\"However, this alone is not sufficient: builds may still leak timestamps or have other nondeterminisms.\" 后面是 nixpkgs 里这类问题的跟踪情况。
- 以上为项目自述，我们没有复现。

## 我们文档里的引用
> Nix 能做到很高的可复现性，但官方也说明构建仍可能泄漏时间戳，所以不要承诺比特级可复现，承诺"内容寻址的产物 + 校验"就够了。

## 是否一致
一致。"官方也说明构建仍可能泄漏时间戳"就是原文那句限定。

## 我们如何解读
这条引用准确，结论（不承诺比特级，承诺内容寻址 + 校验）和证据强度匹配。一个小出入：原文说的是 Nix 是"极好的起点"，"很高的可复现性"是我们对它的概括；nixpkgs 的实际复现率页面后面有进度数据，我没有读。

## 保留意见
- 这个页面是 NixOS 社区的进度页，不是 Nix 包管理器的正式规范。
- 可复现性说的是同源同产物，和环境恢复的"初始状态一致"是两回事；后者要靠快照 + 探针（电信文档 §2.3 已写）。
