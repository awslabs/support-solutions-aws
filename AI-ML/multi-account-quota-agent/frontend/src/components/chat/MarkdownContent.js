// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import React, { useEffect, useRef, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import Box from '@cloudscape-design/components/box';
import Link from '@cloudscape-design/components/link';
import CodeBlock from './CodeBlock';
import styles from './chat.module.css';

const REMARK_PLUGINS = [remarkGfm];

// Concatenates the text of a hast node. Fenced code blocks only contain text.
function hastText(node) {
  if (!node) return '';
  if (node.type === 'text') return node.value;
  return (node.children || []).map(hastText).join('');
}

function Pre({ node }) {
  const codeElement = (node.children || []).find((child) => child.type === 'element' && child.tagName === 'code');
  const classNames = (codeElement && codeElement.properties && codeElement.properties.className) || [];
  const languageClass = [].concat(classNames).find((name) => String(name).startsWith('language-'));
  const language = languageClass ? String(languageClass).slice('language-'.length) : undefined;
  return <CodeBlock code={hastText(codeElement || node).replace(/\n$/, '')} language={language} />;
}

function MarkdownLink({ href, children }) {
  if (!href) return <>{children}</>;
  return (
    <Link external fontSize="inherit" href={href} rel="noopener noreferrer" externalIconAriaLabel="Opens in a new tab">
      {children}
    </Link>
  );
}

// Markdown headings are smaller than page headings and keep the document outline below the page h1.
const heading = (variant, tagOverride) =>
  function Heading({ children }) {
    return (
      <div className={styles.heading}>
        <Box variant={variant} tagOverride={tagOverride}>
          {children}
        </Box>
      </div>
    );
  };

// A wide table scrolls sideways inside the bubble. It only becomes a tab stop when it actually scrolls,
// so keyboard users can reach the hidden columns.
function ScrollableTable({ children }) {
  const ref = useRef(null);
  const [scrollable, setScrollable] = useState(false);
  useEffect(() => {
    const element = ref.current;
    if (!element) return undefined;
    const update = () => setScrollable(element.scrollWidth > element.clientWidth + 1);
    update();
    if (typeof ResizeObserver === 'undefined') return undefined;
    const observer = new ResizeObserver(update);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  const a11y = scrollable ? { tabIndex: 0, role: 'region', 'aria-label': 'Table, scrollable' } : {};
  return (
    <div ref={ref} className={styles.tableWrap} {...a11y}>
      {children}
    </div>
  );
}

const COMPONENTS = {
  h1: heading('h3', 'h2'),
  h2: heading('h3', 'h2'),
  h3: heading('h4', 'h3'),
  h4: heading('h5', 'h4'),
  h5: heading('h5', 'h4'),
  h6: heading('h5', 'h4'),
  a: MarkdownLink,
  code: ({ children }) => <Box variant="awsui-inline-code">{children}</Box>,
  pre: Pre,
  table: ({ children }) => (
    <ScrollableTable>
      <table className={styles.table}>{children}</table>
    </ScrollableTable>
  ),
  // react-markdown turns the column alignment (:---: in the Markdown) into a text-align style.
  th: ({ children, style }) => (
    <th scope="col" style={style}>
      {children}
    </th>
  ),
  td: ({ children, style }) => <td style={style}>{children}</td>,
  // Images are not fetched: a remote image URL in a reply would make the browser contact that host.
  img: ({ alt }) => (alt ? <span>{alt}</span> : null),
};

// If Markdown rendering ever throws, show the reply as plain text instead of blanking the page.
class MarkdownBoundary extends React.Component {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  render() {
    if (this.state.failed) return <span className={styles.userText}>{this.props.text}</span>;
    return this.props.children;
  }
}

const MarkdownContent = React.memo(function MarkdownContent({ text }) {
  return (
    <MarkdownBoundary text={text}>
      <div className={styles.markdown}>
        <ReactMarkdown remarkPlugins={REMARK_PLUGINS} components={COMPONENTS}>
          {text.trim()}
        </ReactMarkdown>
      </div>
    </MarkdownBoundary>
  );
});

export default MarkdownContent;
