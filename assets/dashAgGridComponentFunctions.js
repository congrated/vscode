
var dagcomponentfuncs = window.dashAgGridComponentFunctions = window.dashAgGridComponentFunctions || {};

// 自定义 SVG 原生渲染器
dagcomponentfuncs.SvgRenderer = function (props) {
    if (!props.value) {
        return null;
    }
    return React.createElement('div', {
        dangerouslySetInnerHTML: { __html: props.value },
        style: {
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            height: '100%',
            width: '100%',
            overflow: 'hidden'
        }
    });
};
