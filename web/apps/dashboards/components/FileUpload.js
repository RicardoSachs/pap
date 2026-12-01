// web/apps/dashboards/components/FileUpload.js
// ---------------------------------------------------------------------------
// OURS. Uploading a file, the same in every site that offers it.
//
// Two panels, act on the left and see on the right:
//
//   LEFT   title, what is expected, and a header always in the same order:
//          [format] [where the file comes from] [file]. The second slot is
//          the template to fill in when the file is ours, or `source` - a
//          link to whoever publishes it - when it is someone else's. Under
//          the header, on a line of its own, the state of the chosen file;
//          then the site's own fields (extra), the buttons (actions) and
//          the echo of what happened.
//   RIGHT  the preview of what the file brings, with an empty state that
//          says what will appear there. Nothing seen on the right has
//          touched the database yet; the panel says so.
//
// This component does NOT know what is inside the file nor how it loads:
// every site has its endpoint, its report and its flow (review and load; or
// review and choose between completing and correcting). What it unifies is
// where everything lives, so the operator who learned to load valor cuota
// knows how to load the next module without looking again. That is why the
// <input type=file> is exposed with forwardRef: the site keeps reading the
// file the way it did.
// ---------------------------------------------------------------------------
'use client';

import { forwardRef } from 'react';

import Echo from './Echo';
import FileFormat from './FileFormat';
import { apiUrl } from '../lib/spp';

const FileUpload = forwardRef(function FileUpload({
  title,
  description,
  format,
  template = null,
  source = null,
  accept = '.xlsx,.xls,.csv',
  fileName = null,
  onChange,
  extra = null,
  actions = null,
  echo = '',
  footer = null,
  previewTitle = 'File preview',
  previewStatus = null,
  preview = null,
  previewEmpty = 'Choose a file and you will see what it brings here, before anything touches the database.',
}, ref) {
  return (
    <div className="spp-two-up">
      <div className="panel">
        <div className="panel-title">{title}</div>
        {description && <p className="page-sub">{description}</p>}

        {/* The fixed header. The icon goes FIRST: it is the question one
            asks before choosing the file, not after. */}
        <div className="controls upload-header">
          <FileFormat formatKey={format} />
          {template && (
            <a className="btn" href={apiUrl(template)}>↓ Template · XLSX</a>
          )}
          {!template && source}
          <input ref={ref} type="file" accept={accept} className="date-input"
            aria-label="File to upload" onChange={onChange} />
          {/* No sheet selector: the reader takes the first one. A "Sheet
              (optional)" box was one more question for the operator and
              almost never had an answer other than the first. */}
        </div>
        {/* Always under the header: next to the input it wrapped or not
            depending on what else the header carried, and two uploads on
            one page read as two different forms. */}
        {fileName && <p className="page-sub dim upload-file">{fileName}</p>}

        {extra}
        {actions && <div className="controls" style={{ marginTop: 12 }}>{actions}</div>}
        <Echo echo={echo} />
        {footer && <div className="controls" style={{ marginTop: 12 }}>{footer}</div>}
      </div>

      <div className="panel">
        <div className="panel-title">{previewTitle}</div>
        {preview ? (
          <>
            {previewStatus && <p className="page-sub">{previewStatus}</p>}
            {preview}
          </>
        ) : (
          <p className="page-sub dim">{previewEmpty}</p>
        )}
      </div>
    </div>
  );
});

export default FileUpload;
