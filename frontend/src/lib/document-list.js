export function filterDocumentList(documents, { docQuery, docStatus, docKind }, previewRole) {
  const query = docQuery.trim().toLowerCase();
  return documents.filter(document =>
    (!previewRole || previewRole === 'admin' || document.accessRoles?.includes(previewRole)) &&
    (docStatus === 'all' || (docStatus === 'active' ? !!document.active : !document.active)) &&
    (docKind === 'all' || document.kind === docKind) &&
    (document.title + ' ' + document.reference + ' ' + document.sections.map(section => section.text).join(' '))
      .toLowerCase().includes(query),
  );
}
