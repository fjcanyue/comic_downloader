from __future__ import annotations

import json
from urllib.parse import quote

from lxml import etree  # pyright: ignore[reportAttributeAccessIssue]
from selenium.common.exceptions import TimeoutException
from selenium.webdriver.support.ui import WebDriverWait

from downloader.browser.modes import REQUESTS_MODE
from downloader.comic import Comic, ComicBook, ComicSource, ComicVolume, logger
from downloader.sources.parsing import finalize_comic_info, http_url, parse_warning

# 漫画状态码映射
STATUS_MAP = {'0': '完结', '1': '连载', '2': '暂停'}

# API 成功状态码
API_SUCCESS_CODE = 200

DECODE_IMAGES_JS = """
return (async () => {
    if (!window.__cimg?.r) {
        await new Promise((resolve, reject) => {
            const script = document.createElement('script');
            script.src = '/assets/runtime/chapter-decoder.js';
            script.onload = resolve;
            script.onerror = () => reject(new Error('GoDa 阅读器脚本加载失败'));
            document.head.appendChild(script);
        });
    }
    return window.__cimg.r(ENCODED_IMAGES);
})();
"""


class ManhuafreeComic(ComicSource):
    name = 'GoDa漫画'
    base_url = 'https://manhuafree.com'
    browser_mode = REQUESTS_MODE
    download_requires_driver = True
    download_interval = 2
    config_file = 'manhuafree.json'
    enable = True

    def __init__(self, output_dir, http, driver, overwrite=True, *, profile=None):
        super().__init__(output_dir, http, driver, overwrite, profile=profile)

    def _api_get(self, path, params=None):
        """调用 API 并返回 JSON 数据，失败返回 None"""
        api_url = f'{self.config["api_base_url"]}{path}'
        resp = None
        try:
            resp = self.http.get(
                api_url,
                params=params,
                headers={'Referer': self.base_url, 'User-Agent': 'Mozilla/5.0'},
                timeout=30,
            )
            resp.raise_for_status()
            return resp.json()
        except Exception as e:
            logger.error('API 请求失败: {}, 错误: {}', api_url, e, exc_info=True)
            return None
        finally:
            if resp is not None:
                resp.close()

    def _extract_mid(self, root, url):
        """从页面提取 data-mid 属性"""
        mid_nodes = root.xpath(self.config['info_mid_attr'])
        if not mid_nodes:
            logger.error('无法从页面提取 data-mid: {}', url)
            return None
        mid = str(mid_nodes[0]).strip()
        if not mid:
            logger.error('data-mid 为空: {}', url)
            return None
        return mid

    def search(self, keyword):
        logger.info('开始在 {} 搜索: {}', self.name, keyword)
        search_url = f'{self.base_url}/s/{quote(keyword, safe="")}'
        arr = []
        try:
            root = self.__parse_html__(search_url)
            if root is None:
                self.search_error = '无法获取或解析搜索页面'
                logger.error("搜索 '{}' 失败，无法获取或解析页面: {}", keyword, search_url)
                return arr

            items = self.parse_xpath_list(
                root, self.config['search_xpath'], self.config['search_extract']
            )
            if not items:
                logger.info(
                    "在 {} 搜索 '{}' 时未找到结果，可能无结果或页面结构变更.",
                    self.name,
                    keyword,
                )
                return arr

            for item in items:
                comic = self._parse_search_item(item)
                if comic:
                    arr.append(comic)
        except Exception as e:
            self.search_error = str(e) or type(e).__name__
            logger.error("在 {} 搜索 '{}' 期间发生错误: {}", self.name, keyword, e, exc_info=True)
            return arr
        logger.info("{} 搜索 '{}' 完成, 共找到 {} 条结果.", self.name, keyword, len(arr))
        return arr

    def _parse_search_item(self, item):
        """解析单个搜索结果"""
        try:
            url_part = item.get('url')
            if not url_part:
                self.search_error = '部分搜索条目缺少漫画地址，已保留其余有效结果'
                logger.warning('解析到一个没有URL的漫画条目，已跳过。')
                return None
            comic = Comic()
            comic.url = http_url(url_part, self.base_url + '/')
            if not comic.url:
                raise ValueError('搜索条目缺少有效 HTTP 地址')
            name_text = item.get('name') or ''
            comic.name = name_text.strip() or '未知漫画'
            comic.author = ''
            logger.debug('找到漫画: {}, URL: {}', comic.name, comic.url)
            return comic
        except Exception as e:
            self.search_error = f'部分搜索条目解析失败: {e}'
            logger.error('解析漫画条目时出错: {}, 错误: {}', item, e, exc_info=True)
            return None

    def info(self, url):
        logger.info('开始获取 {} 动漫详细信息: {}', self.name, url)
        root = self.__parse_html__(url)
        if root is None:
            logger.error('获取动漫详细信息失败，无法获取或解析页面内容: {}', url)
            return None

        mid = self._extract_mid(root, url)
        if not mid:
            return None
        logger.debug('提取到 data-mid: {}', mid)

        data = self._api_get('/api/manga/get', params={'mid': mid})
        if data is None:
            return None

        if not data.get('status') and data.get('code') != API_SUCCESS_CODE:
            logger.error('API 返回错误状态')
            return None

        manga = data.get('data', {})
        if not manga:
            logger.error('API 返回数据为空')
            return None

        return self._build_comic(manga, url)

    def _build_comic(self, manga, url):
        """从 API 数据构建 Comic 对象"""
        comic = Comic()
        comic.url = url
        comic.name = manga.get('title', '').strip() or '未知漫画'
        comic.author = ''

        # 状态
        status_code = str(manga.get('status', ''))
        status_value = STATUS_MAP.get(status_code, status_code)
        if status_value:
            comic.metadata.append({'k': '状态', 'v': status_value})

        # 简介
        desc = manga.get('desc', '')
        if desc:
            comic.metadata.append({'k': '简介', 'v': desc.strip()})

        # 章节列表
        comic_book = ComicBook()
        comic_book.name = '连载'

        slug = manga.get('slug', '')
        chapters = manga.get('chapters', [])
        if not isinstance(chapters, list):
            parse_warning(comic_book, '章节数据不是列表，无法解析章节。')
            chapters = []
        for chapter in chapters:
            attrs = chapter.get('attributes', {}) if isinstance(chapter, dict) else {}
            if not isinstance(attrs, dict):
                attrs = {}
            ch_title = attrs.get('title')
            ch_slug = attrs.get('slug')
            if (
                isinstance(ch_title, str)
                and ch_title.strip()
                and isinstance(ch_slug, str)
                and ch_slug.strip()
                and isinstance(slug, str)
                and slug.strip()
            ):
                ch_url = f'{self.base_url}/manga/{quote(slug, safe="")}/{quote(ch_slug, safe="")}'
                comic_book.vols.append(ComicVolume(ch_title.strip(), ch_url, comic_book.name))
            else:
                parse_warning(comic_book, '部分章节缺少有效标题或路径，已保留其余章节。')

        comic_book.vols.reverse()
        comic.books.append(comic_book)

        logger.info(
            '{} 动漫详细信息获取完成: {}, 共 {} 个章节.',
            self.name,
            comic.name,
            len(comic_book.vols),
        )
        return finalize_comic_info(comic, url)

    def __parse_imgs__(self, url):
        if self.driver is None:
            raise RuntimeError('GoDa 漫画需要浏览器驱动加载章节图片')
        self.driver.get(url)
        try:
            return WebDriverWait(self.driver, self._browser_wait_seconds()).until(
                lambda driver: self._reader_images(driver.page_source, url)
            )
        except TimeoutException as exc:
            raise RuntimeError('GoDa 阅读器加载超时，未获取到完整的章节图片列表') from exc

    def _reader_images(self, html, url):
        # 阅读器按阅读顺序插入所有页，未滚动到的图片 src 仍是占位图。
        root = etree.HTML(html)
        if root is None:
            return []
        pages = root.xpath('//*[@id="chapcontent"]//img[@data-path]')
        if pages:
            return self._image_urls([page.get('data-src') for page in pages], url)

        # 阅读器使用的 API 域名可能不可用，此时改用下载器配置的 API。
        chapters = root.xpath('//*[@id="chapterContent" and @data-ms and @data-cs]')
        if chapters and '获取数据失败' in ''.join(chapters[0].itertext()):
            chapter = chapters[0]
            return self._chapter_images(chapter.get('data-ms'), chapter.get('data-cs'))
        return []

    def _chapter_images(self, mid, chapter_id):
        data = self._api_get('/api/v2/chapter/getinfo', params={'m': mid, 'c': chapter_id})
        if not data or not data.get('status'):
            raise RuntimeError('GoDa 阅读器和章节 API 均未能获取章节数据')
        images = data.get('data', {}).get('info', {}).get('images')
        if not isinstance(images, dict):
            raise RuntimeError('GoDa 章节 API 未返回图片信息')
        pages = images.get('images')
        if isinstance(pages, str):
            # 由站点自己的阅读器脚本解码，不在本地维护编码规则。
            script = DECODE_IMAGES_JS.replace('ENCODED_IMAGES', json.dumps(pages))
            pages = self.driver.execute_script(script)
        if not isinstance(pages, list) or not pages:
            raise RuntimeError('GoDa 章节图片列表为空或格式异常')
        host = self.config['img_hosts']['2' if str(images.get('line')) == '2' else 'default']
        pages.sort(key=lambda page: page.get('order', 0))
        return self._image_urls([page.get('url') for page in pages], host)

    @staticmethod
    def _image_urls(paths, base_url):
        urls = []
        for path in paths:
            image_url = http_url(path, base_url)
            if not image_url:
                raise RuntimeError('GoDa 章节图片地址缺失或无效')
            urls.append(image_url)
        return urls
