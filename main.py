import math
import os
import sys
from dataclasses import dataclass
from json import JSONDecodeError

from loguru import logger

# Disable Selenium Manager stats to Plausible
os.environ['SE_AVOID_STATS'] = 'true'

from downloader import agent_cli
from downloader.download.job_archive import parse_archive_query
from downloader.download.job_browser import parse_task_query
from downloader.download.selection import parse_selection
from downloader.runtime_config import RuntimeConfig
from downloader.shell import Shell
from downloader.sources import validate_runtime_config_sources

INTERRUPT_EXIT_CODE = 130
CONFIG_ERROR_EXIT_CODE = 1
USAGE_ERROR_EXIT_CODE = 2


USAGE = """用法:
  comic_downloader [下载路径]
  comic_downloader agent --help     AI 工具的非交互式 JSON 接口
  comic_downloader [下载路径] search <关键词>
  comic_downloader [下载路径] info <漫画URL>
  comic_downloader [下载路径] download <漫画URL>
  comic_downloader [下载路径] download_vols <漫画URL> <章节序号> [起始序号] [截止序号]
  comic_downloader [下载路径] download_vols <漫画URL> 1:2,4-6 2:1
  comic_downloader [下载路径] tasks [状态] [页码]
  comic_downloader [下载路径] tasks [状态] [页码] find <关键词>
comic_downloader [下载路径] tasks <任务ID> [状态] [页码] [find <关键词>]
  comic_downloader [下载路径] archive [list [页码]]
  comic_downloader [下载路径] archive [list [页码]] find <关键词>
  comic_downloader [下载路径] archive <任务ID>
comic_downloader [下载路径] archive show <任务ID> [页码] [find <关键词>]
  comic_downloader [下载路径] archive restore <任务ID>
  comic_downloader [下载路径] archive batch [find <关键词>]
  comic_downloader [下载路径] archive batch restore [find <关键词>]
  comic_downloader [下载路径] archive batch list [页码]
  comic_downloader [下载路径] archive batch show <批次ID> [页码]
  comic_downloader [下载路径] archive batch apply/cancel <批次ID>
  comic_downloader [下载路径] sources
  comic_downloader [下载路径] check [动漫源序号|代码名|all]
  comic_downloader [下载路径] retry [任务序号|任务ID|all]

选项:
  -d, --debug     输出调试日志到终端
  -c, --config <文件>  指定运行配置文件
  --search-timeout <秒>  HTTP 源单源搜索超时（默认 15s）
  --search-driver-timeout <秒>  浏览器源单源搜索超时（默认 35s）
  --overwrite     覆盖已存在的下载文件
  --plain         使用文本交互，不自动进入键盘分栏浏览
  -h, --help      显示帮助

直接子命令使用完整 URL；搜索结果序号仅在交互式 shell 内有效。
交互式搜索后可 ↑↓ 选择，Enter 同屏详情，d 整本下载；Tab 切入详情后 v 下载所选卷/话，均需确认。
详情区空格标记起点，移动到同卷终点后 v 下载连续多话；再按空格清除起点。
详情区 x 勾选或取消单话、范围或整卷，b 核对并下载勾选项，X 清空勾选。
多选示例 v 1:2,4-6 2:1 下载第 1 卷第 2、4 到 6 话和第 2 卷第 1 话。
详情区 f 查找卷名/话名，n/N 循环匹配，g 输入卷序号和话序号跳转（如 1 80）；/ 筛选漫画。
详情区 ←/→ 收起/展开当前卷，z/Z 全部收起/展开；查找或跳转自动展开命中卷，保留原序号。
browse 重新打开，Esc 返回命令行。
交互式 more 查看网站分页状态，more manhuagui 加载漫画柜下一页并保留原序号；p next 只翻缓存。
download_vols 的一个范围参数表示截止序号，两个表示起始和截止，均从 1 开始。
tasks 状态：all / unfinished / failed / completed / pending；任务列表另支持 running / interrupted。
tasks 默认第一页；next / prev 仅用于交互会话，直接子命令使用明确页码。
tasks find 按漫画名、源代码或 ID 查找；find 后所有词均为关键词，忽略大小写且全部匹配。
tasks <任务ID> 和 archive show <任务ID> 的 find 按卷名与话名查找，保留章节原序号。
archive 仅归档已完成计划，可恢复，不改变漫画文件；find 按漫画名、源代码或 ID 查找归档。
archive next / prev 仅用于交互会话并保留查找条件；直接子命令使用明确页码。
archive batch 仅预览已完成任务；按固定批次 ID 执行 apply 或 cancel，show 可跨进程查看候选及结果。
archive batch restore 仅预览已完成归档的批量恢复；确认后移回任务列表，不自动下载。
退出码: 0 成功；1 执行/配置失败；2 参数错误；130 用户中断。
"""


@dataclass(frozen=True)
class RuntimeOptions:
    overwrite: bool
    runtime_config: RuntimeConfig | None
    plain: bool = False


class RuntimeConfigLoadError(Exception):
    pass


class CommandUsageError(ValueError):
    pass


def main() -> int:
    args = sys.argv[1:]
    if args[:1] == ['agent']:
        return agent_cli.main(args[1:])
    return _terminal_main(args)


def _terminal_main(args: list[str]) -> int:
    if '-h' in args or '--help' in args:
        print(USAGE)
        return 0

    try:
        runtime_options = _configure_runtime(args)
        output_path, subcommand, subcommand_args = _parse_command(args)
    except RuntimeConfigLoadError as e:
        print(e)
        return CONFIG_ERROR_EXIT_CODE
    except CommandUsageError as e:
        print(f'参数错误：{e}\n使用 --help 查看用法。')
        return USAGE_ERROR_EXIT_CODE

    shell = Shell(
        output_path,
        overwrite=runtime_options.overwrite,
        runtime_config=runtime_options.runtime_config,
    )
    shell.plain = runtime_options.plain

    try:
        return _run_command(shell, subcommand, subcommand_args)
    except KeyboardInterrupt:
        shell.presenter.farewell()
        return INTERRUPT_EXIT_CODE
    except Exception as e:
        logger.exception('命令执行失败')
        print(f'操作失败：{e}。详细信息见 comic_downloader.log。')
        return CONFIG_ERROR_EXIT_CODE
    finally:
        shell.context.destroy()


def _configure_runtime(args: list[str]) -> RuntimeOptions:
    logger.remove()
    if '-d' in args or '--debug' in args:
        logger.add(
            sys.stderr,
            level='DEBUG',
            filter=lambda record: not record['extra'].get('browser_preview', False),
        )
        args[:] = [arg for arg in args if arg not in {'-d', '--debug'}]

    overwrite = False
    if '--overwrite' in args:
        overwrite = True
        args[:] = [arg for arg in args if arg != '--overwrite']

    plain = '--plain' in args
    args[:] = [arg for arg in args if arg != '--plain']

    config_path = _pop_config_path(args)
    if any(arg in {'-c', '--config'} or arg.startswith('--config=') for arg in args):
        raise CommandUsageError('--config 只能指定一次。')
    search_timeout = _pop_positive_float_option(args, '--search-timeout')
    search_driver_timeout = _pop_positive_float_option(args, '--search-driver-timeout')
    runtime_config = _load_runtime_config(config_path) if config_path else None
    if search_timeout is not None or search_driver_timeout is not None:
        base_config = runtime_config or RuntimeConfig()
        runtime_config = base_config.with_search_overrides(
            timeout_seconds=search_timeout,
            driver_timeout_seconds=search_driver_timeout,
        )

    logger.add('comic_downloader.log', rotation='500 MB', level='INFO')
    return RuntimeOptions(overwrite=overwrite, runtime_config=runtime_config, plain=plain)


def _pop_positive_float_option(args: list[str], option_name: str) -> float | None:
    prefix = f'{option_name}='
    raw_value: str | None = None
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == option_name:
            if raw_value is not None:
                raise CommandUsageError(f'{option_name} 只能指定一次。')
            if index + 1 >= len(args):
                raise CommandUsageError(f'{option_name} 需要指定大于 0 的秒数。')
            raw_value = args[index + 1]
            del args[index : index + 2]
            continue
        if arg.startswith(prefix):
            if raw_value is not None:
                raise CommandUsageError(f'{option_name} 只能指定一次。')
            raw_value = arg[len(prefix) :]
            del args[index]
            continue
        index += 1

    if raw_value is None:
        return None
    try:
        value = float(raw_value)
    except ValueError:
        raise CommandUsageError(f'{option_name} 必须是大于 0 的数字。') from None
    if not math.isfinite(value) or value <= 0:
        raise CommandUsageError(f'{option_name} 必须是大于 0 的数字。')
    return value


def _load_runtime_config(config_path: str) -> RuntimeConfig:
    try:
        runtime_config = RuntimeConfig.load(config_path)
        validate_runtime_config_sources(runtime_config)
        return runtime_config
    except (OSError, JSONDecodeError, ValueError) as e:
        raise RuntimeConfigLoadError(f'配置文件加载失败: {e}') from e


def _pop_config_path(args: list[str]) -> str | None:
    for index, arg in enumerate(list(args)):
        if arg in {'-c', '--config'}:
            if index + 1 >= len(args) or args[index + 1].startswith('-'):
                raise RuntimeConfigLoadError('配置文件加载失败: --config 需要指定配置文件路径')
            config_path = args[index + 1]
            del args[index : index + 2]
            return config_path
        if arg.startswith('--config='):
            config_path = arg.split('=', 1)[1]
            if not config_path:
                raise RuntimeConfigLoadError('配置文件加载失败: --config 需要指定配置文件路径')
            del args[index]
            return config_path
    return None


def _parse_command(args: list[str]) -> tuple[str, str | None, list[str]]:
    subcommands = {
        'search',
        'info',
        'download',
        'download_vols',
        'tasks',
        'archive',
        'sources',
        'check',
        'retry',
    }
    subcommand = None
    subcommand_args = []
    output_path = os.getcwd()

    if any(arg.startswith('-') for arg in args):
        raise CommandUsageError('存在未知选项；请检查选项拼写。')
    if args:
        if args[0] in subcommands:
            subcommand = args[0]
            subcommand_args = args[1:]
        else:
            output_path = args[0]
            if len(args) > 1 and args[1] in subcommands:
                subcommand = args[1]
                subcommand_args = args[2:]
            elif len(args) > 1:
                raise CommandUsageError(f'未知子命令：{args[1]}')
    _validate_command(subcommand, subcommand_args)
    return output_path, subcommand, subcommand_args


def _validate_command(subcommand: str | None, args: list[str]) -> None:
    if subcommand is None:
        return
    if subcommand == 'tasks':
        _validate_task_command(args)
        return
    if subcommand == 'archive':
        try:
            parse_archive_query(args)
        except ValueError as exc:
            raise CommandUsageError(str(exc)) from exc
        return
    optional_commands = {'sources': 0, 'retry': 1, 'check': 1}
    if subcommand in optional_commands:
        if len(args) > optional_commands[subcommand]:
            raise CommandUsageError(
                f'{subcommand} 最多接受 {optional_commands[subcommand]} 个参数。'
            )
        return
    if not args or not ' '.join(args).strip():
        raise CommandUsageError(f'{subcommand} 缺少参数。')
    if subcommand == 'search':
        return
    if not args[0].startswith(('https://', 'http://')):
        raise CommandUsageError('直接子命令需要完整的漫画 URL；序号仅用于交互式 shell。')
    if subcommand in {'info', 'download'}:
        if len(args) != 1:
            raise CommandUsageError(f'{subcommand} 只接受一个漫画 URL。')
        return
    _validate_volume_args(args)


def _validate_volume_args(args: list[str]) -> None:
    if any(':' in value for value in args[1:]):
        try:
            parse_selection(args[1:])
        except ValueError as exc:
            raise CommandUsageError(str(exc)) from exc
        return
    if not 2 <= len(args) <= 4:  # noqa: PLR2004 - URL plus group and optional range
        raise CommandUsageError('download_vols 需要 URL、分组序号，以及可选的截止或起始/截止序号。')
    try:
        indices = [int(value) for value in args[1:]]
    except ValueError:
        raise CommandUsageError('分组和范围序号必须是正整数。') from None
    if any(value < 1 for value in indices):
        raise CommandUsageError('序号从 1 开始，必须是正整数。')
    if len(indices) == 3 and indices[1] > indices[2]:  # noqa: PLR2004
        raise CommandUsageError('起始序号不能大于截止序号。')


def _validate_task_command(args: list[str]) -> None:
    try:
        parse_task_query(args)
    except ValueError as exc:
        raise CommandUsageError(str(exc)) from exc


def _run_command(shell: Shell, subcommand: str | None, subcommand_args: list[str]) -> int:
    shell.paginate_output = subcommand is None
    if subcommand == 'search':
        shell.do_s(' '.join(subcommand_args))
    elif subcommand == 'info':
        shell.do_i(' '.join(subcommand_args))
    elif subcommand == 'download':
        shell.do_d(' '.join(subcommand_args))
    elif subcommand == 'download_vols':
        _run_download_vols(shell, subcommand_args)
    elif subcommand == 'tasks':
        shell.do_tasks(' '.join(subcommand_args))
    elif subcommand == 'archive':
        shell.do_archive(' '.join(subcommand_args))
    elif subcommand == 'sources':
        shell.do_sources('')
    elif subcommand == 'check':
        shell.do_check(' '.join(subcommand_args))
    elif subcommand == 'retry':
        shell.do_retry(' '.join(subcommand_args))
    else:
        shell.cmdloop()
        return 0
    return 0 if shell.last_command_ok else CONFIG_ERROR_EXIT_CODE


def _run_download_vols(shell: Shell, subcommand_args: list[str]) -> None:
    url = subcommand_args[0]
    vols_args = ' '.join(subcommand_args[1:])

    shell.do_i(url)

    if shell.context.comic is None:
        print('获取动漫详情失败，无法下载章节。')
        shell.last_command_ok = False
        return

    shell.do_v(vols_args)


if __name__ == '__main__':
    raise SystemExit(main())
