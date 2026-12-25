"""Shared vector icons for the desktop application."""
from functools import lru_cache
from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap,QIcon,QPainter
from PySide6.QtSvg import QSvgRenderer
from .theme import colors

PATHS={
 'home':'M3 11 12 3 21 11V20H15V14H9V20H3Z',
 'queue':'M9 5H21M9 12H21M9 19H21M3 5H4M3 12H4M3 19H4',
 'scores':'M4 4H10Q12 4 12 6Q12 4 14 4H20V19H14Q12 19 12 21Q12 19 10 19H4ZM12 6V21',
 'cloud':'M6 18A5 5 0 0 1 6 8A6 6 0 0 1 18 9A4.5 4.5 0 1 1 18 18ZH6',
 'help':'M21 12A9 9 0 1 1 3 12A9 9 0 1 1 21 12M9 9C9 5 15 5 15 9Q15 11 12 12V14M12 17V17.4',
 'music':'M9 17V5L20 3V15M9 17A3.5 3 0 1 1 2 17A3.5 3 0 1 1 9 17M20 15A3.5 3 0 1 1 13 15A3.5 3 0 1 1 20 15M9 9L20 7',
 'video':'M3 5H21V19H3ZM10 9L15 12L10 15Z',
 'upload':'M3 15V20H21V15M12 15V3M7 8L12 3L17 8',
 'link':'M10 7L13 4A5 5 0 0 1 20 11L17 14M7 10L4 13A5 5 0 0 0 11 20L14 17M8 16L16 8',
 'play':'M6 4L20 12L6 20Z',
 'pause':'M8 4V20M16 4V20',
 'rewind':'M5 4V20M19 5L8 12L19 19Z',
 'wave':'M2 10V14M6 6V18M10 3V21M14 7V17M18 5V19M22 10V14',
 'add':'M5 12H19M12 5V19',
 'down':'M6 9L12 15L18 9',
 'back':'M14 5L7 12L14 19',
 'arrow':'M10 5L17 12L10 19',
 'refresh':'M20 9A8 8 0 1 0 20 15M20 4V9H15',
 'folder':'M2 6Q2 4 4 4H9L12 7H20Q22 7 22 9V18Q22 20 20 20H4Q2 20 2 18ZM3 10H21',
 'check':'M4 12L10 18L20 6',
 'save':'M12 4V16M7 11L12 16L17 11M3 16V21H21V16',
 'stop':'M6 6H18V18H6Z',
 'gear':'M12 9A3 3 0 1 0 12 15A3 3 0 1 0 12 9M9 3H15L16 6 19 6 22 11 20 13 20 16 17 20 14 19 12 22 7 20 7 17 3 16 2 11 5 9 5 6 8 6Z',
 'pen':'M4 16L16 4L20 8L8 20L3 21ZM13 7L17 11',
 'clip':'M8 5H4V21H20V5H16M8 3H16V7H8ZM8 12H16M8 16H14',
 'search':'M17 10A7 7 0 1 1 3 10A7 7 0 0 1 17 10M15 15L21 21',
 'book':'M5 3H19V21H5ZM8 8H16M8 12H16M8 16H13',
 'piano':'M2 5H22V19H2ZM7 5V14M12 5V14M17 5V14M9 14V19M15 14V19',
 'close':'M6 6L18 18M6 18L18 6'
}

PATHS.update({
 'sun':'M12 2V4M2 12H4M12 20V22M20 12H22M5 5L6.4 6.4M17.6 17.6L19 19M5 19L6.4 17.6M17.6 6.4L19 5M17 12A5 5 0 1 1 7 12A5 5 0 1 1 17 12',
 'moon':'M21 13A9 9 0 1 1 11 3A7 7 0 0 0 21 13Z',
 'grid':'M3 3H10V10H3ZM14 3H21V10H14ZM3 14H10V21H3ZM14 14H21V21H14Z',
 'options':'M3 6H7M11 6H21M3 18H13M17 18H21M11 6A2 2 0 1 1 7 6A2 2 0 1 1 11 6M17 18A2 2 0 1 1 13 18A2 2 0 1 1 17 18',
 'panelLeft':'M3 5Q3 3 5 3H19Q21 3 21 5V19Q21 21 19 21H5Q3 21 3 19ZM9 3V21',
 'panelRight':'M3 5Q3 3 5 3H19Q21 3 21 5V19Q21 21 19 21H5Q3 21 3 19ZM15 3V21',
 'panelBottom':'M3 5Q3 3 5 3H19Q21 3 21 5V19Q21 21 19 21H5Q3 21 3 19ZM3 15H21',
 'focus':'M3 9V4H8M16 4H21V9M21 15V20H16M8 20H3V15',
 'locate':'M12 2V6M12 18V22M2 12H6M18 12H22M20 12A8 8 0 1 1 4 12A8 8 0 1 1 20 12M13 12A1 1 0 1 1 11 12A1 1 0 1 1 13 12',
 'info':'M22 12A10 10 0 1 1 2 12A10 10 0 1 1 22 12M12 7V7.3M11 11H12V17M11 17H13',
 'undo':'M9 4L3 10L9 16M3 10H15A5 5 0 0 1 15 20H10',
 'redo':'M15 4L21 10L15 16M21 10H9A5 5 0 0 0 9 20H14',
 'trash':'M4 6H20M9 6V3H15V6M6 7L7 21H17L18 7M10 10V17M14 10V17',
 'minus':'M5 12H19', 'enter':'M3 12H21M14 5L21 12L14 19',
 'more':'M4 12h.2M12 12h.2M20 12h.2',
 'done':'M1 12L6 17L16 7M9 14L12 17L22 7',
 'nocam':'M2 2L22 22M3 6V18H16V16M7 6H16V10L21 7V17L19 16',
 'queue':'M8 5H21M8 12H21M8 19H21M3 5H3.4M3 12H3.4M3 19H3.4',
 'piano':'M2 6Q2 4 4 4H20Q22 4 22 6V18Q22 20 20 20H4Q2 20 2 18ZM7 4V13M12 4V13M17 4V13M7 16V20M12 16V20M17 16V20'
})
LOGO="""<svg width="128" height="128" viewBox="0 0 128 128" xmlns="http://www.w3.org/2000/svg">
<rect width="128" height="128" rx="32" fill="#407dda"/>
<path d="M25 34h16v62H25zM47 50h16v46H47zM69 60h15v36H69zM91 52h13v44H91z" fill="#ffffff"/>
<path fill="#ffffff" d="M53 21h11v21H53zM76 22h11v30H76z"/>
<circle cx="98" cy="27" r="8" fill="#ffffff"/></svg>"""

def raster(svg,size):
    p=QPixmap(size,size)
    p.fill(Qt.transparent)
    a=QPainter(p)
    QSvgRenderer(svg.encode()).render(a)
    a.end()
    return p

def icon(name,color=None,size=20,*,checked=None):
    return _icon(name,color or colors['ink'],size,checked)

@lru_cache(maxsize=192)
def _icon(name,color,size,checked):
    if name=='logo':
        return QIcon(raster(LOGO,192))
    svg='<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><path d="'+PATHS[name]+'" stroke="COLOR" fill="none" stroke-width="1.75" stroke-linejoin="round" stroke-linecap="round"/></svg>'
    result=QIcon(raster(svg.replace('COLOR',color or colors['ink']),size*3))
    if checked:
        result.addPixmap(raster(svg.replace('COLOR',checked),size*3),QIcon.Normal,QIcon.On)
    return result


